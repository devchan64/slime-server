"""잠금 에셋으로 필드·도시의 이동 가능 위치와 양방향 연결을 구성한다."""
from app import rule_codes, story_fields
from app.domain import story_regions
from app.domain.battle_lighting import LIGHTING_KEYS
from app.domain.field_terrain import EDGES, HEIGHT_MOVEMENT, MOVEMENT_VERSION, TERRAIN
from app.domain.map_obstacles import OBJECTS, TEXTURE, object_obstacles
from slime_engine.billboard import display_record
from slime_engine.field import OBJECT_KIND, WARD_TOWER, tower_cells, tower_start
from slime_engine.geometry import COLUMNS, ROWS, board_cells, point, rectangle_cells
from slime_engine.city import TERRAIN_CODES, TERRAIN_ROWS, city_grid
from slime_engine.terrain import (
    BRIDGES, ELEVATIONS, RAMPS, FIELD_BLOCKED_TILES as BLOCKED, ElevationGridError, field_blocked_cells,
)
from slime_engine.layout import CONNECTIONS, DIRECTION, TARGET, edge_position, matches_direction

from app.rule_errors import RuleError
from app.waypoints import waypoint_arrival

BUILDING_ORIGIN = "origin"
BUILDING_WIDTH = "width"
BUILDING_HEIGHT = "height"
WORLD_UNAVAILABLE = rule_codes.WORLD_UNAVAILABLE
EDGE_OFFSET = "edgeOffset"
TOWER_TEXTURE = "ward-tower-v1"
TERRAIN_VISUAL_KEYS = (MOVEMENT_VERSION, ELEVATIONS, BRIDGES, RAMPS, *LIGHTING_KEYS)
TILE_VISUAL_KEYS = ("cliffTextureKey", "cliffOverrides", "groundOverrides", "groundDecals")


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


def field_visuals(terrain, tiles, properties):
    """이동 판정과 같은 잠금 원장에서 공개 필드의 표시 정보를 구성한다."""
    view = {key: terrain[key] for key in TERRAIN_VISUAL_KEYS if key in terrain}
    view.update({key: tiles[key] for key in TILE_VISUAL_KEYS if key in tiles})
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


def safe_start_position(field):
    """도시는 지정 시작점, 야외는 결계탑에 인접한 통행 가능 칸을 사용한다."""
    start = field["spawn"]["startPoint"]
    if field.get("town"):
        return start.copy()
    neighbor = tower_start(point(start), field["cells"])
    if neighbor is not None:
        return dict(column=neighbor[0], row=neighbor[1])
    raise RuleError(WORLD_UNAVAILABLE, "안전 귀환 위치가 없습니다.")



# 가람편 공개 실행본의 initial 시즌 이동 범위
EARLY_MAPS = frozenset(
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


EXPEDITION_MAPS = frozenset({
    "clover-bank", "mill-ridge", "salt-flat", "dry-creek", "crystal-cut",
    "root-trail", "moss-clearing", "lantern-wood", "ash-edge", "cinder-path",
    "old-boundary-gate", "dawn-overlook",
    "whiteridge-pass", "whiteridge", "windknot-road", "windknot",
    "jaeul-road", "jaeul", "jaeul-sluice", "starwell",
})
INITIAL_MAPS = EARLY_MAPS | EXPEDITION_MAPS
STORY_PROGRESS = "garamPlayback"
COMPLETED_SCENES = "completedScenes"


def unlocked_destination(data, destination):
    """기존 이동 범위는 유지하고 두 개의 문을 마친 캐릭터에게 후속 원정지를 연다."""
    from app.story_continuation import SECOND_END

    dedicated = story_fields.owner(destination)
    if not story_regions.belongs_to_story(data, destination, dedicated_story=dedicated):
        return False
    if dedicated or story_regions.is_world_player(data):
        return True
    if story_regions.current_story(data) == story_regions.TRACE:
        return destination in story_regions.TRACE_MAPS
    if destination in EARLY_MAPS:
        return True
    progress = data.get(STORY_PROGRESS)
    if not isinstance(progress, dict) or destination not in EXPEDITION_MAPS:
        return False
    completed = progress.get(COMPLETED_SCENES)
    return isinstance(completed, list) and SECOND_END in completed


def gates_for(terrain, gates):
    connections = []
    for gate in gates[CONNECTIONS]:
        x, y = edge_position(terrain, gate[DIRECTION], gate[EDGE_OFFSET])
        connections.append(dict(gate, column=x, row=y))
    return connections


RESIDENCE = "residence"
FACILITY = "facility"
CITY_MOVEMENT_VERSION = HEIGHT_MOVEMENT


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
    """지형을 먼저 검증하고 건물과 장식이 차지하는 칸을 통행 집합에서 제외한다."""
    try:
        blocked, elevations = city_grid(layout)
    except ElevationGridError as error:
        raise ValueError(f"{name} 도시 높이 격자 오류: {error}") from error
    except ValueError as error:
        raise ValueError(f"{name} {error}") from error
    width, height = layout[COLUMNS], layout[ROWS]
    cells = set(board_cells(width, height)) - blocked
    terrain = dict(columns=width, rows=height, terrainMovementVersion=CITY_MOVEMENT_VERSION,
                   elevations=elevations)
    buildings = [city_building(b, properties, facility_index) for b in layout["buildings"]]
    facilities = []
    for b in buildings:
        cells.difference_update(rectangle_cells(b[BUILDING_ORIGIN], b[BUILDING_WIDTH], b[BUILDING_HEIGHT]))
        facilities.append({k: b[k] for k in ("facilityId", "name", "entrance") if k in b})
    for obj in layout.get(OBJECTS, []):
        cells.difference_update(object_obstacles(obj, properties))
    return {
        "name": name,
        "town": True,
        "terrain": terrain,
        "buildings": buildings,
        "cells": cells,
        EDGES: set(),
        "tiles": layout[TERRAIN_ROWS],
        "codes": dict(TERRAIN_CODES),
        "connections": layout[CONNECTIONS],
        "facilities": facilities,
        "spawn": {"startPoint": layout["startPoint"], "safeRadius": width + height},
        "slots": {},
        "sizes": {},
    }


def blocked_edge_view(edges: set[frozenset[tuple[int, int]]]) -> list[dict]:
    """양방향 차단 경계를 좌표 순으로 고정해 같은 지도는 항상 같은 응답을 만든다."""
    return [
        dict(start=dict(column=x1, row=y1), end=dict(column=x2, row=y2))
        for (x1, y1), (x2, y2) in sorted(sorted(edge) for edge in edges)
    ]


def link_maps(maps, cities, policy):
    for name, field in maps.items():
        town = field.get("town", False)
        width, height = field[TERRAIN][COLUMNS], field[TERRAIN][ROWS]
        blocked = [
            {"column": x, "row": y}
            for x, y in board_cells(width, height)
            if (x, y) not in field["cells"]
        ]
        guards = []
        for gate in field[CONNECTIONS]:
            dest = gate[TARGET]
            if town:
                reverse = [
                    g
                    for g in maps[dest][CONNECTIONS]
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
            connections=field[CONNECTIONS],
            guardCenters=guards,
            facilities=field.get("facilities", []),
            terrainRows=field["tiles"],
            terrainCodes=field["codes"],
            **field["spawn"],
        )
        # 이전 지도에서 경계가 누락된 경우와 명시적으로 전부 허용한 경우를 구분한다.
        if EDGES in field:
            field["view"].update(blockedEdges=blocked_edge_view(field[EDGES]))
    for field in maps.values():
        for gate in field[CONNECTIONS]:
            waypoint_arrival(field["view"], gate, maps[gate[TARGET]]["view"])


def attach_world_catalog(fields, asset):
    from app.postgres_game_layout import calculate_world_map_positions

    positions = calculate_world_map_positions(fields)
    names = asset("map_names/index.yaml")["includes"]["maps"]
    layout = asset("world-map.yaml")["maps"]
    if fields.keys() != names.keys() or fields.keys() != layout.keys():
        raise ValueError("월드맵 이름과 표시 대상 불일치")
    if len({(n["column"], n["row"]) for n in layout.values()}) != len(fields):
        raise ValueError("월드맵 위치 중복")
    for key, field in fields.items():
        node = layout[key]
        translations = asset("map_names/" + names[key])
        base = dict(id=key, name=translations["ko"], nameTranslations=translations,
                    safeTown=field["view"]["safeTown"])
        links = []
        for gate in field[CONNECTIONS]:
            other = layout[gate[TARGET]]
            reverse = fields[gate[TARGET]][CONNECTIONS]
            if (not matches_direction(node, other, gate[DIRECTION])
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
        for gate in field[CONNECTIONS]:
            destination = fields[gate[TARGET]]["worldV2"]
            connections.append(dict(
                gate,
                targetName=destination["name"],
                targetNameTranslations=destination["nameTranslations"],
                targetSafeTown=destination["safeTown"],
            ))
        view[CONNECTIONS] = connections
        for guard in view["guardCenters"]:
            city = fields[guard["cityId"]]["worldV2"]
            guard["name"] = f'{city["name"]} 경비센터'
