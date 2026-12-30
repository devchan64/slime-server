"""스토리 맵을 변경하지 않고 오픈월드의 양방향 통로와 이동·배치 판정을 함께 구성한다."""
from slime_engine.geometry import BLOCKED, point
from slime_engine.layout import CONNECTIONS, EAST, WEST

from app.domain.battle_lighting import MOSS_CLEARING
from app.domain.field_terrain import CELLS, SPAWN_CELLS, TERRAIN, large_spawn_cells, road_buffer
from app.domain.story_regions import RIDGE, TERRACE, WORLD_EXTENSION, is_world_player
from app.field_movement import can_step
from app.story_world import BASIC_LINK, CODES, GATE_ID, TILES, TRANSLATIONS, VIEW, WAYPOINT_LINK, WORLD
from app.waypoints import waypoint_arrival

VARIANT = "openWorldField"
LEGACY = "worldV1"
ROAD = "dirt-road"
CLEARING_EXIT = (0, 16)
RIDGE_EXIT = (31, 15)
NAME = "name"
WORLD_POSITIONS = {RIDGE: (-2, -2), TERRACE: (-3, -2)}
CONNECTED = WORLD_EXTENSION | {MOSS_CLEARING}


def for_player(fields, data):
    if not is_world_player(data):
        return fields
    return {name: field.get(VARIANT, field) for name, field in fields.items()}


def add_gate(field, target, direction, cell):
    origin = field[WORLD][GATE_ID]
    other = target[WORLD]
    destination = other[GATE_ID]
    x, y = cell
    inside = dict(column=x + (1 if direction == WEST else -1), row=y)
    edge = dict(column=x, row=y)
    if not can_step(field, inside, edge) or not can_step(field, edge, inside):
        raise ValueError("월드 출구 안쪽으로 왕복할 수 없습니다.")
    gate = dict(id=f"{origin}-to-{destination}", target=destination, direction=direction,
                targetWaypointId=f"{destination}-to-{origin}", edgeOffset=y, column=x, row=y,
                name="동쪽 웨이포인트" if direction == EAST else "서쪽 웨이포인트")
    if any(g[GATE_ID] == gate[GATE_ID] or point(g) == cell for g in field[CONNECTIONS]):
        raise ValueError("기존 출구와 월드 전용 출구가 겹칩니다.")
    visible = dict(gate, targetName=other[NAME], targetNameTranslations=other[TRANSLATIONS],
                   targetSafeTown=False)
    field[CONNECTIONS] = [*field[CONNECTIONS], gate]
    field[VIEW] = dict(field[VIEW], connections=[*field[VIEW][CONNECTIONS], visible])
    for key, keys in ((LEGACY, BASIC_LINK), (WORLD, WAYPOINT_LINK)):
        link = {k: gate[k] for k in keys}
        field[key] = dict(field[key], connections=[*field[key][CONNECTIONS], link])
    return gate


def outdoor_copy(source, name):
    field = source.copy()
    rows = list(source[TILES])
    cells = source[CELLS].copy()
    if name == RIDGE:
        x, y = RIDGE_EXIT
        code = rows[y][x - 1]
        if field[CODES][code] != ROAD or len(rows[y]) != x + 1:
            raise ValueError("월드 출구에 연결할 흙길의 위치를 확인하세요.")
        rows[y] = rows[y][:x] + code
        cells.add(RIDGE_EXIT)
        blocked = [pos for pos in source[VIEW][BLOCKED] if point(pos) != RIDGE_EXIT]
        field[VIEW] = dict(source[VIEW], terrainRows=rows, blocked=blocked)
    if name in WORLD_POSITIONS:
        x, y = WORLD_POSITIONS[name]
        for key in (LEGACY, WORLD):
            field[key] = dict(source[key], column=x, row=y)
    protected = road_buffer(source[TERRAIN], rows, source[CODES])
    spawn = source[SPAWN_CELLS] - protected
    if name == MOSS_CLEARING:
        spawn.discard(CLEARING_EXIT)
    field.update(tiles=rows, cells=cells, road_buffer=protected, spawn_cells=spawn,
                 large_spawn_cells=large_spawn_cells(spawn, source[TERRAIN]))
    return field


def attach(fields):
    """선택 지역이 설치된 경우에만 두 출구의 통행 가능 여부를 검사한 다음 한꺼번에 등록한다."""
    if not WORLD_EXTENSION.intersection(fields):
        return
    if not CONNECTED.issubset(fields):
        raise ValueError("월드 전용 통로에 필요한 지역이 누락되었습니다.")
    variants = {key: outdoor_copy(fields[key], key) for key in CONNECTED}
    clearing, ridge = variants[MOSS_CLEARING], variants[RIDGE]
    west = add_gate(clearing, ridge, WEST, CLEARING_EXIT)
    east = add_gate(ridge, clearing, EAST, RIDGE_EXIT)
    waypoint_arrival(clearing[VIEW], west, ridge[VIEW])
    waypoint_arrival(ridge[VIEW], east, clearing[VIEW])
    for key, field in variants.items():
        fields[key][VARIANT] = field
