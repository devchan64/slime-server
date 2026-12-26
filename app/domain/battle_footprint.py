"""전투 체급과 점유 영역. 저장 체력과 전투 중 표시 체력의 생존 판정을 구분한다."""
from slime_engine.geometry import BLOCKED, COLUMNS, ROWS, point, square_cells
from .health_precision import read_health_hundredths

SIZE = "sizeClass"
APPEARANCE = "appearance"
GIANT = "giant"
MEDIUM = "medium"
LARGE = "large"
HUGE = "huge"
SIZE_RANK = {"small": 0, MEDIUM: 1, LARGE: 2, HUGE: 3}
UNITS = "units"
ID = "id"
POSITION = "position"


def battle_unit_size(unit: dict) -> str:
    return unit.get(SIZE) or (LARGE if unit.get(APPEARANCE) == GIANT else MEDIUM)


def size_rank(unit: dict) -> int:
    """실제 전투에서는 미등록 체급을 거부한다."""
    return SIZE_RANK[battle_unit_size(unit)]


def footprint(unit, position, board):
    width = 2 if size_rank(unit) >= SIZE_RANK[LARGE] else 1
    return square_cells(position, board, width)


def battle_unit_cells(unit, position, definition):
    """이전 표시 API에서는 미등록 체급을 한 칸으로 취급한다."""
    width = 2 if battle_unit_size(unit) in (LARGE, HUGE) else 1
    return square_cells(position, definition, width)


def battle_blocked_anchors(battle, unit, definition):
    blocked = {point(cell) for cell in battle[BLOCKED]}
    for other in battle[UNITS]:
        if other[ID] != unit[ID] and read_health_hundredths(other) > 0:
            blocked.update(battle_unit_cells(other, other[POSITION], definition))
    return [dict(column=x, row=y) for y in range(definition[ROWS]) for x in range(definition[COLUMNS])
            if battle_unit_cells(unit, dict(column=x, row=y), definition) & blocked]
