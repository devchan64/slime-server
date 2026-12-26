"""전투 체급과 점유 영역. 저장 체력과 전투 중 표시 체력의 생존 판정을 구분한다."""
from slime_engine.geometry import BLOCKED, point
from slime_engine.spawn import blocked_anchors
from slime_engine.units import (
    APPEARANCE, GIANT, HUGE, LARGE, MEDIUM, SIZE, SIZE_RANK, battle_unit_cells, battle_unit_size, footprint, size_rank,
)
from .health_precision import read_health_hundredths

BATTLEFIELD = "battlefield"
UNITS = "units"
ID = "id"
POSITION = "position"


def battle_blocked_anchors(battle, unit, definition):
    blocked = {point(cell) for cell in battle[BLOCKED]}
    for other in battle[UNITS]:
        if other[ID] != unit[ID] and read_health_hundredths(other) > 0:
            blocked.update(battle_unit_cells(other, other[POSITION], definition))
    return blocked_anchors(definition, blocked, lambda position: battle_unit_cells(unit, position, definition))
