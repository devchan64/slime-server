"""잠금 맵과 발행 대상 원장에서 기본 채널을 구성한다."""
from app.domain import spawn_policy
from app import world_fields, world_mutation_spawn
from app.domain import world_channels, world_season
from app.repositories import world_seasons
from app.domain import game_states, encounter_arenas
from app.domain.spawn_count import COUNT, PLACEMENT, PLACEMENT_RANDOM, PLACEMENT_TYPE, roll_spawn_count, spawn_bounds
from app.domain.battle_footprint import SIZE
from app.domain.field_terrain import (
    SPAWN_CELLS, TERRAIN, field_terrain_for_movement,
    large_spawn_cells, overlaps_safe_zone, road_buffer,
)
from app.domain.map_obstacles import OBJECTS, field_blocked_edges
from app.domain.field_encounter import DISPOSITION, MONSTERS, STATE
from app.domain.vitality import SPAWN
from slime_engine.units import footprint_width
from slime_engine.spawn import SPAWNS, plan_formation, spawn_positions
from app.postgres_game_movement import surface
import argparse
from slime_engine.facing import DEFAULT_FACING
from slime_engine.field_spawn import spawn_candidates
from slime_engine.geometry import COLUMNS, ROWS, distance as distance, point as point
import random
from uuid import uuid4

import yaml
from psycopg.types.json import Jsonb

from app.content_release import collect
from app.db import connect
from app.postgres_game_maps import (
    attach_world_catalog, city_facilities, field_cells, field_visuals, gates_for, link_maps, town_map,
)
from app.story_world import extend as extend_story_worlds
from app.map_asset_source import open_verified_map_read_snapshot, read_verified_map_source_document, validate_map_asset_sources

from app.terrain_costs import BATTLE_COSTS, field_cost_view, release_costs

ENCOUNTER_MAP_PATH = "battlefield_encounters.yaml"
MAP_BATTLEFIELDS = "mapBattlefields"
BATTLEFIELD_PATH = "terrain/battlefields/{}.yaml"
PARTY_POLICY = "party/eligibility.yaml"
MAXIMUM_PARTY_MEMBERS = "maximumPartyMembers"
FIELD_TILE_CODES = "field_tiles/codes.yaml"
POSITIONS = spawn_policy.POSITIONS
SPAWN_VERSION = "spawnVersion"
ENCOUNTER_VERSION = "encounterCatalogVersion"
ENCOUNTER_INDEX = "monster_encounters/index.yaml"
SPAWN_GROUPS = "spawn_groups"
SPAWN_ENCOUNTERS = "spawn_encounters"
RESERVATIONS = "reservations"
UNTIL = "until"
FIELD_NAME = "name"


def validate_spawn_capacity(board: dict, party_limit: int, size: str, maximum: int) -> None:
    """가장 큰 편성이 들어가면 일부를 뺀 작은 편성도 같은 칸을 사용할 수 있다."""
    units = []
    for side, count in ((game_states.ALLY_SIDE, party_limit), (game_states.ENEMY_SIDE, maximum)):
        positions = board[SPAWNS[side]]
        if count > len(positions):
            raise ValueError("조우 인원이 전장 시작 칸 수를 초과합니다.")
        for position in positions[:count]:
            unit = dict(side=side, position=position)
            if side == game_states.ENEMY_SIDE:
                unit[SIZE] = size
            units.append(unit)
    if plan_formation(board, units) is None:
        raise ValueError("최대 조우 인원의 체급에 맞는 시작 칸이 부족합니다.")


def validate_field_encounters(arenas, groups, encounters, party_limit, asset, costs):
    """추첨 결과와 무관하게 해당 필드의 모든 일반 전장에서 최대 편성을 검사한다."""
    limits = set()
    for group in groups:
        encounter = encounters[group.get("encounterId", group["kind"])]
        _, maximum = spawn_bounds(encounter)
        limits.add((encounter[SIZE], maximum))
    if not limits:
        return
    if not arenas:
        raise ValueError("몬스터를 배치한 필드에 전장이 없습니다.")
    for identifier in arenas:
        raw = asset(BATTLEFIELD_PATH.format(identifier))
        board = {COLUMNS: raw[COLUMNS], ROWS: raw[ROWS], **surface(raw, table=costs), **spawn_positions(raw)}
        for size, maximum in limits:
            try:
                validate_spawn_capacity(board, party_limit, size, maximum)
            except ValueError as error:
                raise ValueError(f"{identifier} ({size}, {maximum}) {error}") from error


def create_monsters(name, groups, encounters, terrain, spawn, cells, sizes=None, slots=None):
    fixed = [point(p) for g in groups for p in g[PLACEMENT].get(POSITIONS, [])]
    if len(set(fixed)) != len(fixed):
        raise ValueError(f"고정 위치 중복 {name}")
    free = cells - set(fixed)
    large_cells = large_spawn_cells(cells, terrain)
    monsters = []
    packs = []
    ids = set()
    for group in groups:
        placement = group[PLACEMENT]
        kind = group["kind"]
        encounter = encounters[group.get("encounterId", kind)]
        size = encounter[SIZE]
        allowed = large_cells if footprint_width(size) == 2 else cells

        def safe_overlap(cell):
            x, y = cell
            return overlaps_safe_zone(dict(column=x, row=y), size, terrain, spawn)

        if placement[PLACEMENT_TYPE] == game_states.PLACEMENT_FIXED:
            positions = list(map(point, placement[POSITIONS]))
        elif placement[PLACEMENT_TYPE] == PLACEMENT_RANDOM and placement[COUNT] > 0:
            choices = sorted(spawn_candidates(free & allowed, placement, size, terrain, spawn))
            positions = random.sample(choices, placement[COUNT])
            free.difference_update(positions)
        else:
            raise ValueError(f"잘못된 배치 {name}")
        siblings = []
        for i, cell in enumerate(positions):
            mid = f"{name}-{kind}" if group["id"] == kind and i == 0 else f"{name}-{group['id']}-{i}-{kind}"
            if mid in ids or cell not in allowed or safe_overlap(cell):
                raise ValueError(f"배치 불가 {mid} {cell}")
            ids.add(mid)
            if sizes is not None:
                sizes[mid] = size
            policy, resolved = spawn_policy.resolve_slot(group, encounter, i, len(positions))
            if slots is not None:
                slots[mid] = dict(group=policy, index=i, encounter=resolved)
            pos = dict(column=cell[0], row=cell[1])
            monster = dict(id=mid, monsterInstanceId=str(uuid4()), position=pos, facing=DEFAULT_FACING,
                           enemyCount=roll_spawn_count(resolved),
                           disposition=policy[DISPOSITION], state=game_states.MONSTER_AVAILABLE, until=0, battleId=None,
                           movement=dict(group["movement"], origin=pos.copy(), nextAt=0, turn=0))
            if group.get("encounterId"):
                monster["encounterId"] = group["encounterId"]
            spawn_policy.mark_spawn(monster, policy, resolved)
            if spawn_policy.MIN_GAP in policy:
                packs.append((monster, siblings, choices))
            siblings.append(monster)
            monsters.append(monster)
    for pack, siblings, choices in packs:
        spawn_policy.place_pack(pack, siblings, monsters, choices)
    return monsters


def refresh_spawn_version(world: dict, field: dict, now: float) -> bool:
    """채널 잠금 안에서만 호출한다. 진행 중인 조우와 재출현 대기를 보존하고 다음 틱에 재시도한다."""
    version = field.get(SPAWN_VERSION)
    if version is None or world.get(SPAWN_VERSION, 0) >= version or world.get(RESERVATIONS):
        return False
    for monster in world[MONSTERS]:
        if monster[STATE] == game_states.MONSTER_COOLDOWN and monster[UNTIL] <= now:
            continue
        if monster[STATE] != game_states.MONSTER_AVAILABLE:
            return False
    monsters = create_monsters(
        field[FIELD_NAME], field[SPAWN_GROUPS], field[SPAWN_ENCOUNTERS],
        field[TERRAIN], field[SPAWN], field[SPAWN_CELLS],
    )
    for monster in monsters:
        world_mutation_spawn.assign(world, field, monster)
    world[MONSTERS] = monsters
    world[SPAWN_VERSION] = version
    return True


class WorldTemplates(dict):
    """전용 출구를 비워야 하는 필드의 배치 입력만 보존한다. 스토리 로딩 중에는 추가 추첨하지 않는다."""
    def __init__(self):
        super().__init__()
        self.world_spawn_inputs = {}
        self.mutation_fields = {}


def load_worlds(fields_out=None):
    files = collect()

    def ledger(path):
        return yaml.safe_load(files["ledger/" + path])["data"]

    def asset(path):
        return read_verified_map_source_document(path)["data"]

    index = ledger("monster_spawns/index.yaml")
    maps = index["includes"]["maps"]
    encounter_index = ledger(ENCOUNTER_INDEX)
    encounters = {key: ledger("monster_encounters/" + path) for key, path in
                  encounter_index["includes"]["encounters"].items()}
    for encounter in encounters.values():
        spawn_bounds(encounter)
    worlds = WorldTemplates()
    with open_verified_map_read_snapshot() as snapshot:
        validate_map_asset_sources()
        if snapshot[1] != files["map-data.lock.yaml"]:
            raise ValueError("배포본과 맵 잠금 불일치")
        fields = asset("field_waypoints/index.yaml")["includes"]["maps"]
        towns = asset("city_layouts/index.yaml")["includes"]["layouts"]
        if maps.keys() != fields.keys() or maps.keys() & towns.keys():
            raise ValueError("필드와 배치 목록 불일치")
        codes = asset(FIELD_TILE_CODES)
        costs = release_costs(files, field_tiles=codes.values())
        movement_costs = field_cost_view(costs)
        catalog = asset(ENCOUNTER_MAP_PATH)
        arenas = catalog[MAP_BATTLEFIELDS]
        party_limit = ledger(PARTY_POLICY)[MAXIMUM_PARTY_MEMBERS]
        blocked_tiles = costs.blocked_tiles
        species = {key: ledger("monsters/" + path) for key, path in
                   ledger("monsters/index.yaml")["includes"]["monsters"].items()}
        if fields_out is not None:
            facility_index = city_facilities(ledger)
            drops = {key: ledger("monsters/" + path) for key, path in
                     ledger("monsters/drops.yaml")["includes"]["species"].items()}
            from app.monster_profiles import validate_encounters
            validate_encounters(encounters)
            for encounter in encounters.values():
                key = encounter["speciesId"]
                if key not in species or key not in drops:
                    raise ValueError(f"종족 또는 드롭 원장 누락 {key}")
        properties = asset("sprite-display-properties.yaml")
        for name in sorted(fields.keys() | towns.keys()):
            monsters = []
            if name in towns:
                layout = asset("city_layouts/" + towns[name])
                if fields_out is not None:
                    city = town_map(name, layout, properties, facility_index)
                    city["visuals"] = field_visuals(city["terrain"], layout, properties)
                    city["visuals"]["buildings"] = city["buildings"]
                    fields_out[name] = city
            else:
                terrain = field_terrain_for_movement(asset(f"terrain/maps/{name}.yaml"))
                tiles = asset(f"field_tiles/{name}.yaml")
                gates = asset("field_waypoints/" + fields[name])
                connections = gates_for(terrain, gates)
                cells = field_cells(terrain, tiles, gates, codes, properties, blocked_tiles=blocked_tiles)
                protected = road_buffer(terrain, tiles[ROWS], codes)
                spawn_cells = cells - {point(g) for g in connections} - protected
                spawn = asset(f"map_spawns/{name}.yaml")
                groups = ledger("monster_spawns/" + maps[name])
                region_candidates = encounter_arenas.region_candidates_for_map(
                    name, catalog, terrain, arenas[name], cells
                )
                if region_candidates is not None and name == encounter_arenas.MEADOW:
                    asset(BATTLEFIELD_PATH.format(encounter_arenas.GUARDIAN_ARENA))
                validate_field_encounters(arenas[name], groups, encounters, party_limit, asset, costs)
                sizes, slots = {}, {}
                monsters = create_monsters(name, groups, encounters, terrain, spawn, spawn_cells, sizes, slots)
                worlds.mutation_fields[name] = dict(name=name, slots=slots, species=species)
                if name == world_fields.MOSS_CLEARING:
                    worlds.world_spawn_inputs[name] = dict(
                        groups=groups, encounters=encounters, terrain=terrain, spawn=spawn,
                        cells=spawn_cells - {world_fields.CLEARING_EXIT})
                if fields_out is not None:
                    edges = field_blocked_edges(tiles.get(OBJECTS, []), properties)
                    fields_out[name] = dict(name=name, terrain=terrain, tiles=tiles[ROWS], codes=codes, cells=cells,
                                            visuals=field_visuals(terrain, tiles, properties),
                                            connections=connections, spawn_cells=spawn_cells,
                                            large_spawn_cells=large_spawn_cells(spawn_cells, terrain),
                                            road_buffer=protected, spawnVersion=index["version"],
                                            encounterCatalogVersion=encounter_index["version"],
                                            spawn_groups=groups, spawn_encounters=encounters,
                                            edges=edges, spawn=spawn, sizes=sizes, slots=slots,
                                            arenas=arenas[name], species=species, drops=drops, lock=snapshot[1],
                                            costVersion=costs.version,
                                            costs=costs.fp)
                    if region_candidates is not None:
                        fields_out[name][encounter_arenas.REGION_ARENAS] = region_candidates
            worlds[name] = dict(mapDefinitionId=name, version=0, status=game_states.CHANNEL_OPEN, spawnVersion=index["version"],
                                monsters=monsters, parties={}, invitations=[], reservations={}, messages=[])
        if fields_out is not None:
            link_maps(fields_out, towns, ledger("economy/traveler-permit-policy.yaml"))
            for field in fields_out.values():
                field[BATTLE_COSTS] = costs
                field["view"].update(field.pop("visuals"), movementCosts=movement_costs)
            attach_world_catalog(fields_out, asset)
        extend_story_worlds(worlds, fields_out, properties, movement_costs)
        if fields_out is not None:
            world_fields.attach(fields_out)
    return worlds


def initialize(db, worlds):
    from app.costume_policy import policy

    series = policy()[0]
    templates = worlds
    worlds = world_channels.initial_channels(templates, series)
    if worlds is not templates and isinstance(templates, WorldTemplates) and world_fields.CONNECTED.issubset(templates):
        prefix = world_channels.channel_prefix(world_channels.scope(series))
        for name, inputs in templates.world_spawn_inputs.items():
            worlds[prefix + name][MONSTERS] = create_monsters(name, **inputs)
    created = 0
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(73102)")
        if worlds is not templates and world_season.START in series:
            world_seasons.register(db, series)
        directory = db.execute("SELECT * FROM game.channel_directory").fetchall()
        addresses = {row["address"] for row in directory}
        registered = {row["channel_id"]: row["map_definition_id"] for row in directory}
        number = 1
        for name, world in sorted(worlds.items()):
            map_id = world["mapDefinitionId"]
            if name not in registered and isinstance(templates, WorldTemplates) and map_id in templates.mutation_fields:
                for monster in world[MONSTERS]:
                    world_mutation_spawn.assign(world, templates.mutation_fields[map_id], monster)
            created += db.execute("INSERT INTO game.channels(id,data) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                                  (name, Jsonb(world))).rowcount
            data = db.execute("SELECT data FROM game.channels WHERE id=%s FOR UPDATE", (name,)).fetchone()["data"]
            if (registered.get(name, map_id) != map_id or data.get("mapDefinitionId") != map_id
                    or any(data.get(key) != world.get(key) for key in (world_channels.WORLD, world_channels.SEASON))
                    or not isinstance(data.get("monsters"), list) or "format" in data):
                raise ValueError(f"기존 채널 형식 불일치 {name}")
            if name in registered:
                continue
            while f"a{number}" in addresses:
                number += 1
            db.execute("INSERT INTO game.channel_directory(channel_id,map_definition_id,address) VALUES (%s,%s,%s)",
                       (name, map_id, f"a{number}"))
            number += 1
    return created


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--initialize", action="store_true")
    args = parser.parse_args()
    worlds = load_worlds()
    print("검증 채널", len(worlds), "초기 몬스터", sum(len(w["monsters"]) for w in worlds.values()))
    if args.initialize:
        with connect() as db:
            print("신규 채널", initialize(db, worlds))
