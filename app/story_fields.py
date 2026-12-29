"""캐릭터별 전용 지역을 공통 필드와 같은 이동·시야·전장 계약으로 구성한다."""
from functools import lru_cache
import json
from pathlib import Path

from app.domain import game_states
from app.domain.encounter_arenas import FIELD_ARENAS
from slime_engine.geometry import point

ROOT = Path(__file__).resolve().parents[1] / ".local" / "story-fields"
FIELDS, STORY, PLACES = "fields", "story", "places"
MAP, COLUMN, ROW = "mapId", "column", "row"
NAMES, CONNECTIONS, TARGET = "names", "connections", "target"
TERRAIN, TILES, OBJECTS, ROWS = "terrain", "tiles", "objects", "rows"
ARENA_SOURCE, VIEW, WORLD = "arenaSource", "view", "worldV2"
SCENE_ARENAS = "sceneArenas"
STORY_LAYOUTS = "storyBattlefields"
SHARED = (FIELD_ARENAS,"species","drops","lock","costVersion","costs","codes","spawnVersion",
          "encounterCatalogVersion","spawn_encounters","policy")
PACK_PATTERN = "*.json"
THUMBNAIL_PREFIX = "image.ui.world-map."
DIRECTION, GATE_ID, REVERSE = "direction", "id", "targetWaypointId"
BASIC_LINK = (TARGET, DIRECTION)
WAYPOINT_LINK = (*BASIC_LINK, GATE_ID, REVERSE)


@lru_cache(maxsize=1)
def packs():
    result = {}
    seen = set()
    for path in sorted(ROOT.glob(PACK_PATTERN)):
        book = json.loads(path.read_bytes())
        if book[STORY] != path.stem or seen.intersection(book[FIELDS]) or not book[PLACES]:
            raise ValueError(f"전용 지역 등록 충돌 {path.name}")
        seen.update(book[FIELDS])
        result[path.stem] = book
    return result


def owner(name):
    return next((key for key, pack in packs().items() if name in pack[FIELDS]), None)


def build(name, spec, base, properties):
    from app import postgres_game_world as world
    terrain = world.field_terrain_for_movement(spec[TERRAIN])
    tiles = spec[TILES]
    gates = world.gates_for(terrain, spec)
    cells = world.field_cells(terrain, tiles, spec, base["codes"], properties)
    field = {key:base[key] for key in (*SHARED,world.BATTLE_COSTS)}
    field.update(name=name, terrain=terrain, cells=cells, tiles=tiles[ROWS], connections=gates,
                 edges=world.field_blocked_edges(tiles[OBJECTS],properties),
                 spawn=dict(startPoint=dict(column=terrain["columns"]//2,row=terrain[ROWS]//2),safeRadius=1),
                 sizes={}, slots={}, spawn_groups=[], spawn_cells=set(), large_spawn_cells=set(), road_buffer=set())
    names = spec[NAMES]
    # 월드맵은 필드의 출구 좌표와 표시 속성을 받지 않는다. 버전별 전송 키만 복사한다.
    node = dict(id=name, name=names["ko"], nameTranslations=names, safeTown=False,
                column=spec[COLUMN], row=spec[ROW])
    field.update(
        worldV1=dict(node, connections=[{k: gate[k] for k in BASIC_LINK} for gate in gates]),
        worldV2=dict(node, thumbnailId=THUMBNAIL_PREFIX + name,
                     connections=[{k: gate[k] for k in WAYPOINT_LINK} for gate in gates]),
    )
    return field


def bind_scene_arenas(field, spec, fields):
    """전용 지형은 해당 필드의 고정 전투에만 허용한다. 공용 전장 ID는 덮어쓰지 않는다."""
    bindings = spec.get(SCENE_ARENAS, {})
    layouts = spec.get(STORY_LAYOUTS, {})
    if not bindings and not layouts:
        return
    available = {arena for source in fields.values() for arena in source.get(FIELD_ARENAS, ())}
    if not isinstance(layouts, dict) or any(
        not isinstance(key, str) or not key or key in available or not isinstance(raw, dict)
        for key, raw in layouts.items()
    ):
        raise ValueError("전용 지형이 잘못되었거나 공용 전장과 ID가 겹칩니다.")
    available.update(layouts)
    if not isinstance(bindings, dict) or any(
        not isinstance(value, str) or value not in available for value in bindings.values()
    ):
        raise ValueError("장면 전장이 원본 맵에 등록되지 않았습니다.")
    if layouts.keys() - set(bindings.values()):
        raise ValueError("장면에 연결되지 않은 전용 지형입니다.")
    if layouts:
        field[STORY_LAYOUTS] = layouts.copy()
    shared = [key for key in bindings.values() if key not in layouts]
    field[FIELD_ARENAS] = list(dict.fromkeys([*field[FIELD_ARENAS], *shared]))
    field[SCENE_ARENAS] = bindings.copy()


def extend(worlds, fields, properties, costs):
    """게임 시작 시 전용 지역끼리만 연결한다. 공용 채널이나 다른 편의 이름을 덮어쓰지 않는다."""
    from app import postgres_game_world as world
    for pack in packs().values():
        specs = pack[FIELDS]
        if worlds.keys() & specs.keys():
            raise ValueError("기존 채널과 전용 필드 ID가 겹칩니다.")
        for name in specs:
            worlds[name] = dict(mapDefinitionId=name,version=0,status=game_states.CHANNEL_OPEN,
                                spawnVersion=worlds[specs[name][ARENA_SOURCE]]["spawnVersion"],
                                monsters=[],parties={},invitations=[],reservations={},messages=[])
        if fields is None:
            continue
        region = {name:build(name,spec,fields[spec[ARENA_SOURCE]],properties) for name,spec in specs.items()}
        for name, field in region.items():
            bind_scene_arenas(field, specs[name], fields)
        world.link_maps(region, {}, next(iter(region.values()))["policy"])
        for name, field in region.items():
            view = field[VIEW]
            view.update(world.field_visuals(field[TERRAIN],specs[name][TILES],properties),movementCosts=costs)
            for gate in view[CONNECTIONS]:
                other = region[gate[TARGET]][WORLD]
                gate.update(targetName=other["name"],targetNameTranslations=other["nameTranslations"],targetSafeTown=False)
        for place in pack[PLACES]:
            if point(place) not in region[place[MAP]]["cells"]:
                raise ValueError(f"도달 불가 장소 {place}")
        fields.update(region)
