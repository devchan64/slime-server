"""잠금 맵과 발행 대상 원장에서 기본 채널을 구성한다."""
from slime_core import game_states
import argparse
import random
from uuid import uuid4

import yaml
from psycopg.types.json import Jsonb

from app.content_release import collect
from app.db import connect
from app.postgres_game_maps import attach_world_catalog, city_facilities, gates_for, link_maps, town_map
from app.map_asset_source import open_verified_map_read_snapshot, read_verified_map_source_document, validate_map_asset_sources

TERRAIN_COST_LEDGER = "movement/terrain-costs.yaml"
BLOCKED = {"cactus", "boulder", "wall", "water", "shallow-water", "deep-water"}


def point(cell):
    return cell["column"], cell["row"]


def distance(a, b):
    return abs(a[0]-b[0]) + abs(a[1]-b[1])


def field_cells(terrain, tiles, gates, codes, properties):
    width, height = terrain["columns"], terrain["rows"]
    if len(tiles["rows"]) != height or any(len(row) != width for row in tiles["rows"]):
        raise ValueError("필드와 지형 크기 불일치")
    blocked = {tuple(cell) for cell in terrain["blocked"]}
    blocked.update((x, y) for y, row in enumerate(tiles["rows"])
                   for x, code in enumerate(row) if codes[code] in BLOCKED)
    for bridge in terrain.get("bridges", []):
        x, y = point(bridge["start"])
        ex, ey = point(bridge["end"])
        dx, dy = (ex > x)-(ex < x), (ey > y)-(ey < y)
        for i in range(1, abs(ex-x)+abs(ey-y)):
            blocked.discard((x+i*dx, y+i*dy))
    for obj in tiles.get("objects", []):
        x, y = point(obj["position"])
        if obj["kind"] == "ward-tower":
            blocked.add((x, y))
        attrs = obj | properties.get(obj.get("textureKey"), {})
        if attrs.get("billboardBlocksMovement"):
            blocked.update((x+i, y+j) for i in range(attrs["groundFootprintColumns"])
                           for j in range(attrs["groundFootprintRows"]))
    return {(x, y) for y in range(height) for x in range(width)} - blocked


def create_monsters(name, groups, encounters, terrain, spawn, cells, sizes=None, slots=None):
    fixed = [point(p) for g in groups for p in g["placement"].get("positions", [])]
    if len(set(fixed)) != len(fixed):
        raise ValueError(f"고정 위치 중복 {name}")
    free = cells - set(fixed)
    monsters = []
    ids = set()
    for group in groups:
        placement = group["placement"]
        kind = group["kind"]
        encounter = encounters[group.get("encounterId", kind)]
        size = 2 if encounter["sizeClass"] in ("large", "huge") else 1

        def safe_overlap(cell):
            x = min(cell[0], terrain["columns"]-size)
            y = min(cell[1], terrain["rows"]-size)
            return any(distance((x+i, y+j), point(spawn["startPoint"])) <= spawn["safeRadius"]
                       for i in range(size) for j in range(size))

        if placement["type"] == "FIXED":
            positions = list(map(point, placement["positions"]))
        elif placement["type"] == "RANDOM" and placement["count"] > 0:
            center = point(placement["center"])
            choices = sorted(c for c in free if distance(c, center) <= placement["radius"] and not safe_overlap(c))
            positions = random.sample(choices, placement["count"])
            free.difference_update(positions)
        else:
            raise ValueError(f"잘못된 배치 {name}")
        for i, cell in enumerate(positions):
            mid = f"{name}-{kind}" if group["id"] == kind and i == 0 else f"{name}-{group['id']}-{i}-{kind}"
            if mid in ids or cell not in cells or safe_overlap(cell):
                raise ValueError(f"배치 불가 {mid} {cell}")
            ids.add(mid)
            if sizes is not None:
                sizes[mid] = encounter["sizeClass"]
            if slots is not None:
                slots[mid] = dict(group=group, index=i, encounter=encounter)
            pos = dict(column=cell[0], row=cell[1])
            monster = dict(id=mid, monsterInstanceId=str(uuid4()), position=pos, facing="row_positive",
                           disposition=group["disposition"], state="AVAILABLE", until=0, battleId=None,
                           movement=dict(group["movement"], origin=pos.copy(), nextAt=0, turn=0))
            if group.get("encounterId"):
                monster["encounterId"] = group["encounterId"]
            monsters.append(monster)
    return monsters


def field_visuals(terrain, tiles, properties):
    """이동 판정과 같은 잠금 원장에서 공개 필드의 표시 정보를 구성한다."""
    view = {key: terrain[key] for key in (
        "terrainMovementVersion", "elevations", "bridges", "ambientTint", "terrainEffects",
    ) if key in terrain}
    view.update({key: tiles[key] for key in (
        "cliffTextureKey", "cliffOverrides", "groundOverrides", "groundDecals",
    ) if key in tiles})
    objects = []
    for obj in tiles.get("objects", []):
        tower = obj["kind"] == "ward-tower"
        key = "ward-tower-v1" if tower else obj.get("textureKey")
        shared = properties.get(key, {})
        record = obj | shared
        if not tower and shared:
            record.setdefault("billboardBlocksMovement", False)
            if shared.get("billboardAnchorMode") in ("tile-bottom-center", "tile-intersection"):
                record["billboardPlacementAnchor"] = "top" if shared["anchorY"] < .5 else "bottom"
        objects.append(record)
    view["objects"] = objects
    return view


def load_worlds(fields_out=None):
    files = collect()

    def ledger(path):
        return yaml.safe_load(files["ledger/" + path])["data"]

    def asset(path):
        return read_verified_map_source_document(path)["data"]

    costs = ledger(TERRAIN_COST_LEDGER)
    # 필드 정산과 경로 안내가 같은 FP 규칙을 사용한다. 전투 AP는 전달하지 않는다.
    fp_by_tile = {row["tileId"]: row["fp"] for row in costs["rows"]}
    movement_costs = dict(version=costs["version"], rows=[
        dict(tileId=tile, fp=fp) for tile, fp in fp_by_tile.items()
    ])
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
        codes = asset("field_tiles/codes.yaml")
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
                terrain = asset(f"terrain/maps/{name}.yaml")
                if "elevations" in terrain:
                    terrain["elevations"] = [[int(h) for h in row] for row in terrain["elevations"]]
                tiles = asset(f"field_tiles/{name}.yaml")
                gates = asset("field_waypoints/" + fields[name])
                connections = gates_for(terrain, gates)
                cells = field_cells(terrain, tiles, gates, codes, properties)
                spawn_cells = cells - {point(g) for g in connections}
                spawn = asset(f"map_spawns/{name}.yaml")
                groups = ledger("monster_spawns/" + maps[name])
                sizes, slots = {}, {}
                monsters = create_monsters(name, groups, encounters, terrain, spawn, spawn_cells, sizes, slots)
                if fields_out is not None:
                    edges = set()
                    for obj in tiles.get("objects", []):
                        attrs = obj | properties.get(obj.get("textureKey"), {})
                        if (attrs.get("groundFootprintColumns"), attrs.get("groundFootprintRows")) == (3, 2):
                            x, y = point(obj["position"])
                            edges.add(frozenset(((x+1, y), (x+1, y+1))))
                    fields_out[name] = dict(name=name, terrain=terrain, tiles=tiles["rows"], codes=codes, cells=cells,
                                            visuals=field_visuals(terrain, tiles, properties),
                                            connections=connections, spawn_cells=spawn_cells,
                                            edges=edges, spawn=spawn, sizes=sizes, slots=slots,
                                            arenas=arenas[name], species=species, drops=drops, lock=snapshot[1],
                                            costVersion=costs["version"],
                                            costs=fp_by_tile)
            worlds[name] = dict(mapDefinitionId=name, version=0, status=game_states.CHANNEL_OPEN, spawnVersion=index["version"],
                                monsters=monsters, parties={}, invitations=[], reservations={}, messages=[])
        if fields_out is not None:
            link_maps(fields_out, towns, ledger("economy/traveler-permit-policy.yaml"))
            for field in fields_out.values():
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
