"""전투 표현 버전과 저장된 논리 방향의 일관성을 확인한다."""
from slime_engine.facing import FACING_VECTORS

VERSION = "visualVersion"
UNITS = "units"
FACING = "facing"


def validate_visual_state(battle):
    if VERSION not in battle:
        return
    if type(battle[VERSION]) is not int or battle[VERSION] != 1:
        raise ValueError('지원하지 않는 전투 표현 버전입니다.')
    for unit in battle[UNITS]:
        value = unit.get(FACING)
        if type(value) is not str or value not in FACING_VECTORS:
            raise ValueError('전투 유닛의 논리 방향이 누락되었거나 올바르지 않습니다.')
