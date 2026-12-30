"""전용 지역에 공용 지형·이동 정책을 적용하고 같은 지역 안에서만 출구를 연결한다."""
from slime_engine.geometry import COLUMN, COLUMNS, ROW, ROWS, point
from slime_engine.layout import CONNECTIONS, DIRECTION, TARGET

from app import story_fields
from app.domain import game_states
from app.domain.encounter_arenas import FIELD_ARENAS, FIELD_NAME
from app.domain.field_terrain import CELLS, TERRAIN, field_terrain_for_movement
from app.domain.map_obstacles import OBJECTS, field_blocked_edges
from app.postgres_game_maps import field_cells, field_visuals, gates_for, link_maps
from app.story_engine.runtime import MAP_ID
from app.story_fields import FIELDS, NAMES, PLACES
from app.terrain_costs import BATTLE_COSTS

TILES, ARENA_SOURCE, VIEW, WORLD = "tiles", "arenaSource", "view", "worldV2"
KOREAN, TRANSLATIONS = "ko", "nameTranslations"
CODES, SPAWN_VERSION, POLICY = "codes", "spawnVersion", "policy"
SHARED = (FIELD_ARENAS, "species", "drops", "lock", "costVersion", "costs", CODES, SPAWN_VERSION,
          "encounterCatalogVersion", "spawn_encounters", POLICY, BATTLE_COSTS)
THUMBNAIL_PREFIX = "image.ui.world-map."
GATE_ID, REVERSE = "id", "targetWaypointId"
BASIC_LINK = (TARGET, DIRECTION)
WAYPOINT_LINK = (*BASIC_LINK, GATE_ID, REVERSE)


def build(name, spec, base, properties):
    terrain = field_terrain_for_movement(spec[TERRAIN])
    tiles = spec[TILES]
    gates = gates_for(terrain, spec)
    cells = field_cells(terrain, tiles, spec, base[CODES], properties)
    field = {key: base[key] for key in SHARED}
    field.update(name=name, terrain=terrain, cells=cells, tiles=tiles[ROWS], connections=gates,
                 edges=field_blocked_edges(tiles[OBJECTS], properties),
                 spawn=dict(startPoint=dict(column=terrain[COLUMNS] // 2, row=terrain[ROWS] // 2), safeRadius=1),
                 sizes={}, slots={}, spawn_groups=[], spawn_cells=set(), large_spawn_cells=set(), road_buffer=set())
    names = spec[NAMES]
    # 월드맵은 필드의 출구 좌표와 표시 속성을 받지 않는다. 버전별 전송 키만 복사한다.
    node = dict(id=name, name=names[KOREAN], nameTranslations=names, safeTown=False,
                column=spec[COLUMN], row=spec[ROW])
    field.update(
        worldV1=dict(node, connections=[{k: gate[k] for k in BASIC_LINK} for gate in gates]),
        worldV2=dict(node, thumbnailId=THUMBNAIL_PREFIX + name,
                     connections=[{k: gate[k] for k in WAYPOINT_LINK} for gate in gates]),
    )
    return field


def extend(worlds, fields, properties, costs):
    """게임 시작 시 전용 지역끼리만 연결한다. 공용 채널이나 다른 편의 이름을 덮어쓰지 않는다."""
    for pack in story_fields.packs().values():
        specs = pack[FIELDS]
        if worlds.keys() & specs.keys():
            raise ValueError("기존 채널과 전용 필드 ID가 겹칩니다.")
        for name, spec in specs.items():
            worlds[name] = dict(
                mapDefinitionId=name, version=0, status=game_states.CHANNEL_OPEN,
                spawnVersion=worlds[spec[ARENA_SOURCE]][SPAWN_VERSION],
                monsters=[], parties={}, invitations=[], reservations={}, messages=[],
            )
        if fields is None:
            continue
        region = {
            name: build(name, spec, fields[spec[ARENA_SOURCE]], properties)
            for name, spec in specs.items()
        }
        for name, field in region.items():
            story_fields.bind_scene_arenas(field, specs[name], fields)
        link_maps(region, {}, next(iter(region.values()))[POLICY])
        for name, field in region.items():
            view = field[VIEW]
            view.update(field_visuals(field[TERRAIN], specs[name][TILES], properties), movementCosts=costs)
            for gate in view[CONNECTIONS]:
                other = region[gate[TARGET]][WORLD]
                gate.update(targetName=other[FIELD_NAME], targetNameTranslations=other[TRANSLATIONS],
                            targetSafeTown=False)
        for place in pack[PLACES]:
            if point(place) not in region[place[MAP_ID]][CELLS]:
                raise ValueError(f"도달 불가 장소 {place}")
        fields.update(region)
