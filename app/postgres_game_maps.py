"""잠금 에셋으로 필드·도시의 이동 가능 위치와 양방향 연결을 구성한다."""
from app import rule_codes

from app.rule_errors import RuleError
from app.waypoints import waypoint_arrival

WORLD_UNAVAILABLE = rule_codes.WORLD_UNAVAILABLE
TOWER_NEIGHBORS = ((0, 1), (1, 0), (0, -1), (-1, 0))


def safe_start_position(field):
    """도시는 지정 시작점, 야외는 결계탑에 인접한 통행 가능 칸을 사용한다."""
    start = field["spawn"]["startPoint"]
    if field.get("town"):
        return start.copy()
    for dx, dy in TOWER_NEIGHBORS:
        column, row = start["column"] + dx, start["row"] + dy
        if (column, row) in field["cells"]:
            return dict(column=column, row=row)
    raise RuleError(WORLD_UNAVAILABLE, "안전 귀환 위치가 없습니다.")



# 가람편 공개 실행본의 initial 시즌 이동 범위
INITIAL_MAPS = frozenset(
    [
        "meadow",
        "iseulon",
        "mist-lake",
        "reed-crossing",
        "reedhaven",
        "wind-hills",
        "boar-ridge",
        "broken-quarry",
        "stonewarm",
        "grove",
        "old-orchard",
        "windrow-road",
        "granary-flats",
        "grainstead",
        "silver-marsh",
        "pebble-shore",
        "brine-bank",
        "saltford",
    ]
)


def gates_for(terrain, gates):
    width, height = terrain["columns"], terrain["rows"]
    connections = []
    for gate in gates["connections"]:
        side, offset = gate["direction"], gate["edgeOffset"]
        if offset == "center":
            offset = (width if side in ("north", "south") else height) // 2
        x, y = {
            "west": (0, offset),
            "east": (width - 1, offset),
            "north": (offset, 0),
            "south": (offset, height - 1),
        }[side]
        connections.append(dict(gate, column=x, row=y))
    return connections


RESIDENCE = "residence"
FACILITY = "facility"
CITY_MOVEMENT_VERSION = 2


def city_facilities(ledger):
    """공개 배포본에 등록된 시설 종류와 해당 건물의 주민 표시 정보만 읽는다."""
    facilities = {}
    for key, path in ledger("cities/index.yaml")["includes"]["facilities"].items():
        facility = ledger("cities/" + path)
        facilities[key] = dict(facilityKind=facility["kind"], npcs=[])
    for key, path in ledger("npcs/index.yaml")["includes"]["npcs"].items():
        npc = ledger("npcs/" + path)
        facilities[npc["facilityId"]]["npcs"].append(dict(id=key, name=npc["name"]))
    return facilities


def city_building(building, properties, facilities):
    sprite = building["sprite"]
    result = dict(building, sprite=sprite | properties[sprite["textureKey"]])
    if building.get("kind") == RESIDENCE:
        result.update(facilityKind=RESIDENCE, facilityId=None)
    else:
        result.update(kind=FACILITY, **facilities[building["facilityId"]])
    return result


def town_map(name, layout, properties, facility_index):
    width, height = layout["columns"], layout["rows"]
    cells = {
        (x, y) for y, row in enumerate(layout["terrainRows"]) for x, c in enumerate(row) if c not in "whqb"
    }
    # 높이 원장이 없는 평지 도시도 같은 이동 규칙과 크기의 격자를 제공한다.
    elevations = layout.get("elevations")
    if elevations is None:
        elevations = [[0] * width for _ in range(height)]
    if len(elevations) != height or any(len(row) != width for row in elevations):
        raise ValueError(f"{name} 도시 높이 격자 크기가 맞지 않습니다.")
    terrain = dict(columns=width, rows=height, terrainMovementVersion=CITY_MOVEMENT_VERSION,
                   elevations=[[int(value) for value in row] for row in elevations])
    buildings = [city_building(b, properties, facility_index) for b in layout["buildings"]]
    facilities = []
    for b in buildings:
        origin = b["origin"]
        cells.difference_update(
            (origin["column"] + x, origin["row"] + y) for x in range(b["width"]) for y in range(b["height"])
        )
        facilities.append({k: b[k] for k in ("facilityId", "name", "entrance") if k in b})
    for obj in layout.get("objects", []):
        attrs = obj | properties.get(obj.get("textureKey"), {})
        if attrs.get("billboardBlocksMovement"):
            origin = obj["position"]
            cells.difference_update(
                (origin["column"] + x, origin["row"] + y)
                for x in range(attrs["groundFootprintColumns"])
                for y in range(attrs["groundFootprintRows"])
            )
    return {
        "name": name,
        "town": True,
        "terrain": terrain,
        "buildings": buildings,
        "cells": cells,
        "edges": set(),
        "tiles": layout["terrainRows"],
        "codes": dict(d="dry-soil-branches", s="stone", g="grass", p="paving", w="water",
                      h="shallow-water", q="deep-water", r="reed-bed", v="gravel", b="boulder"),
        "connections": layout["connections"],
        "facilities": facilities,
        "spawn": {"startPoint": layout["startPoint"], "safeRadius": width + height},
        "slots": {},
        "sizes": {},
    }


def link_maps(maps, cities, policy):
    for name, field in maps.items():
        town = field.get("town", False)
        width, height = field["terrain"]["columns"], field["terrain"]["rows"]
        blocked = [
            {"column": x, "row": y}
            for y in range(height)
            for x in range(width)
            if (x, y) not in field["cells"]
        ]
        guards = []
        for gate in field["connections"]:
            dest = gate["target"]
            if town:
                reverse = [
                    g
                    for g in maps[dest]["connections"]
                    if g["target"] == name and g.get("targetWaypointId", gate["id"]) == gate["id"]
                ]
                if len(reverse) != 1:
                    raise ValueError(f"도시 연결 불일치 {name}/{gate['id']}")
                gate["targetWaypointId"] = reverse[0]["id"]
            elif dest in cities:
                guards.append(
                    {
                        "id": gate["id"] + "-guard-center",
                        "cityId": dest,
                        "mapId": name,
                        "connectionId": gate["id"],
                        "position": {"column": gate["column"], "row": gate["row"]},
                    }
                )
        field["policy"] = policy
        field["view"] = dict(
            id=name,
            columns=width,
            rows=height,
            blocked=blocked,
            safeTown=town,
            connections=field["connections"],
            guardCenters=guards,
            facilities=field.get("facilities", []),
            terrainRows=field["tiles"],
            terrainCodes=field["codes"],
            **field["spawn"],
        )
    for field in maps.values():
        for gate in field["connections"]:
            waypoint_arrival(field["view"], gate, maps[gate["target"]]["view"])


def attach_world_catalog(fields, asset):
    from app.postgres_game_layout import calculate_world_map_positions

    positions = calculate_world_map_positions(fields)
    names = asset("map_names/index.yaml")["includes"]["maps"]
    layout = asset("world-map.yaml")["maps"]
    if fields.keys() != names.keys() or fields.keys() != layout.keys():
        raise ValueError("월드맵 이름과 표시 대상 불일치")
    offsets = dict(west=(-1, 0), east=(1, 0), north=(0, -1), south=(0, 1))
    if len({(n["column"], n["row"]) for n in layout.values()}) != len(fields):
        raise ValueError("월드맵 위치 중복")
    for key, field in fields.items():
        node = layout[key]
        translations = asset("map_names/" + names[key])
        base = dict(id=key, name=translations["ko"], nameTranslations=translations,
                    safeTown=field["view"]["safeTown"])
        links = []
        for gate in field["connections"]:
            other = layout[gate["target"]]
            delta = [other[k] - node[k] for k in ("column", "row")]
            reverse = fields[gate["target"]]["connections"]
            if (tuple((d > 0) - (d < 0) for d in delta) != offsets[gate["direction"]]
                    or not any(r["target"] == key and r["id"] == gate["targetWaypointId"]
                               and r["targetWaypointId"] == gate["id"] for r in reverse)):
                raise ValueError(f"월드맵 연결 오류 {key}/{gate['id']}")
            links.append({k: gate[k] for k in ("target", "direction", "id", "targetWaypointId")})
        x, y = positions[key]
        field["worldV1"] = dict(base, column=x, row=y, connections=[
            dict(target=g["target"], direction=g["direction"]) for g in links])
        field["worldV2"] = dict(base, column=node["column"], row=node["row"],
                                thumbnailId=node["thumbnailId"], connections=links)

    # 모든 목적지의 번역이 준비된 뒤 클라이언트 표시용 사본만 보강한다.
    for field in fields.values():
        view = field["view"]
        connections = []
        for gate in field["connections"]:
            destination = fields[gate["target"]]["worldV2"]
            connections.append(dict(
                gate,
                targetName=destination["name"],
                targetNameTranslations=destination["nameTranslations"],
                targetSafeTown=destination["safeTown"],
            ))
        view["connections"] = connections
        for guard in view["guardCenters"]:
            city = fields[guard["cityId"]]["worldV2"]
            guard["name"] = f'{city["name"]} 경비센터'
