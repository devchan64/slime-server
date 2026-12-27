"""잠금 맵과 발행 대상 원장에서 기본 채널을 구성한다."""
from app.domain import game_states
from app.domain.battle_footprint import SIZE
from app.domain.field_terrain import (
    MOVEMENT_VERSION, SPAWN_CELLS, TERRAIN, field_terrain_for_movement,
    large_spawn_cells, overlaps_safe_zone, road_buffer,
)
from app.domain.map_obstacles import OBJECTS, TEXTURE, field_blocked_edges, object_obstacles
from app.domain.field_encounter import MONSTERS, STATE
from app.domain.vitality import SPAWN
from slime_engine.units import footprint_width
import argparse
from slime_engine.billboard import display_record
from slime_engine.facing import DEFAULT_FACING
from slime_engine.field_spawn import spawn_candidates
from slime_engine.field import OBJECT_KIND, WARD_TOWER, tower_cells
from slime_engine.geometry import COLUMNS, ROWS, board_cells, distance as distance, point as point
from slime_engine.terrain import BRIDGES, ELEVATIONS, RAMPS, FIELD_BLOCKED_TILES as BLOCKED, field_blocked_cells
import random
from uuid import uuid4

import yaml
from psycopg.types.json import Jsonb

from app.content_release import collect
from app.db import connect
from app.postgres_game_maps import attach_world_catalog, city_facilities, gates_for, link_maps, town_map
from app.map_asset_source import open_verified_map_read_snapshot, read_verified_map_source_document, validate_map_asset_sources

from app.terrain_costs import BATTLE_COSTS, field_cost_view, release_costs

FIELD_TILE_CODES = "field_tiles/codes.yaml"
TOWER_TEXTURE = "ward-tower-v1"
PLACEMENT = "placement"
PLACEMENT_TYPE = "type"
PLACEMENT_RANDOM = "RANDOM"
POSITIONS = "positions"
COUNT = "count"
SPAWN_VERSION = "spawnVersion"
SPAWN_GROUPS = "spawn_groups"
SPAWN_ENCOUNTERS = "spawn_encounters"
RESERVATIONS = "reservations"
UNTIL = "until"
FIELD_NAME = "name"


def field_cells(terrain, tiles, gates, codes, properties, *, blocked_tiles=BLOCKED):
    """교량 상판은 지면 차단만 해제한다. 상판의 결계탑과 장식은 여전히 이동을 막는다."""
    width, height = terrain[COLUMNS], terrain[ROWS]
    objects = tiles.get(OBJECTS, [])
    occupied = tower_cells(objects)
    for obj in objects:
        occupied.update(object_obstacles(obj, properties))
    blocked = field_blocked_cells(
        terrain, tiles[ROWS], codes, blocked_tiles=blocked_tiles, occupied=occupied,
    )
    return set(board_cells(width, height)) - blocked


def create_monsters(name, groups, encounters, terrain, spawn, cells, sizes=None, slots=None):
    fixed = [point(p) for g in groups for p in g[PLACEMENT].get(POSITIONS, [])]
    if len(set(fixed)) != len(fixed):
        raise ValueError(f"고정 위치 중복 {name}")
    free = cells - set(fixed)
    large_cells = large_spawn_cells(cells, terrain)
    monsters = []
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
        for i, cell in enumerate(positions):
            mid = f"{name}-{kind}" if group["id"] == kind and i == 0 else f"{name}-{group['id']}-{i}-{kind}"
            if mid in ids or cell not in allowed or safe_overlap(cell):
                raise ValueError(f"배치 불가 {mid} {cell}")
            ids.add(mid)
            if sizes is not None:
                sizes[mid] = size
            if slots is not None:
                slots[mid] = dict(group=group, index=i, encounter=encounter)
            pos = dict(column=cell[0], row=cell[1])
            monster = dict(id=mid, monsterInstanceId=str(uuid4()), position=pos, facing=DEFAULT_FACING,
                           disposition=group["disposition"], state="AVAILABLE", until=0, battleId=None,
                           movement=dict(group["movement"], origin=pos.copy(), nextAt=0, turn=0))
            if group.get("encounterId"):
                monster["encounterId"] = group["encounterId"]
            monsters.append(monster)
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
    world[MONSTERS] = monsters
    world[SPAWN_VERSION] = version
    return True


def field_visuals(terrain, tiles, properties):
    """이동 판정과 같은 잠금 원장에서 공개 필드의 표시 정보를 구성한다."""
    view = {key: terrain[key] for key in (
        MOVEMENT_VERSION, ELEVATIONS, BRIDGES, RAMPS, "ambientTint", "terrainEffects",
    ) if key in terrain}
    view.update({key: tiles[key] for key in (
        "cliffTextureKey", "cliffOverrides", "groundOverrides", "groundDecals",
    ) if key in tiles})
    objects = []
    for obj in tiles.get(OBJECTS, []):
        tower = obj[OBJECT_KIND] == WARD_TOWER
        key = TOWER_TEXTURE if tower else obj.get(TEXTURE)
        shared = properties.get(key, {})
        if tower or not shared:
            objects.append(obj | shared)
        else:
            objects.append(display_record(obj, shared))
    view[OBJECTS] = objects
    return view


def load_worlds(fields_out=None):
    files = collect()

    def ledger(path):
        return yaml.safe_load(files["ledger/" + path])["data"]

    def asset(path):
        return read_verified_map_source_document(path)["data"]

    index = ledger("monster_spawns/index.yaml")
    maps = index["includes"]["maps"]
    encounters = {key: ledger("monster_encounters/" + path) for key, path in
                  ledger("monster_encounters/index.yaml")["includes"]["encounters"].items()}
    worlds = {}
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
        blocked_tiles = costs.blocked_tiles
        if fields_out is not None:
            facility_index = city_facilities(ledger)
            arenas = asset("battlefield_encounters.yaml")["mapBattlefields"]
            species = {key: ledger("monsters/" + path) for key, path in
                       ledger("monsters/index.yaml")["includes"]["monsters"].items()}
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
                sizes, slots = {}, {}
                monsters = create_monsters(name, groups, encounters, terrain, spawn, spawn_cells, sizes, slots)
                if fields_out is not None:
                    edges = field_blocked_edges(tiles.get(OBJECTS, []), properties)
                    fields_out[name] = dict(name=name, terrain=terrain, tiles=tiles[ROWS], codes=codes, cells=cells,
                                            visuals=field_visuals(terrain, tiles, properties),
                                            connections=connections, spawn_cells=spawn_cells,
                                            large_spawn_cells=large_spawn_cells(spawn_cells, terrain),
                                            road_buffer=protected, spawnVersion=index["version"],
                                            spawn_groups=groups, spawn_encounters=encounters,
                                            edges=edges, spawn=spawn, sizes=sizes, slots=slots,
                                            arenas=arenas[name], species=species, drops=drops, lock=snapshot[1],
                                            costVersion=costs.version,
                                            costs=costs.fp)
            worlds[name] = dict(mapDefinitionId=name, version=0, status=game_states.CHANNEL_OPEN, spawnVersion=index["version"],
                                monsters=monsters, parties={}, invitations=[], reservations={}, messages=[])
        if fields_out is not None:
            link_maps(fields_out, towns, ledger("economy/traveler-permit-policy.yaml"))
            for field in fields_out.values():
                field[BATTLE_COSTS] = costs
                field["view"].update(field.pop("visuals"), movementCosts=movement_costs)
            attach_world_catalog(fields_out, asset)
    return worlds


def initialize(db, worlds):
    created = 0
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(73102)")
        directory = db.execute("SELECT * FROM game.channel_directory").fetchall()
        addresses = {row["address"] for row in directory}
        registered = {row["channel_id"]: row["map_definition_id"] for row in directory}
        number = 1
        for name, world in sorted(worlds.items()):
            created += db.execute("INSERT INTO game.channels(id,data) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                                  (name, Jsonb(world))).rowcount
            data = db.execute("SELECT data FROM game.channels WHERE id=%s FOR UPDATE", (name,)).fetchone()["data"]
            if (registered.get(name, name) != name or data.get("mapDefinitionId") != name
                    or not isinstance(data.get("monsters"), list) or "format" in data):
                raise ValueError(f"기존 채널 형식 불일치 {name}")
            if name in registered:
                continue
            while f"a{number}" in addresses:
                number += 1
            db.execute("INSERT INTO game.channel_directory(channel_id,map_definition_id,address) VALUES (%s,%s,%s)",
                       (name, name, f"a{number}"))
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
