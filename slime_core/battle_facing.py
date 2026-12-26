"""기존 호출 경로를 유지한다. 새 코드는 소유 모듈에서 직접 가져온다."""

from slime_engine.facing import (
    FACING_VECTORS as FACING_VECTORS,
    DEFAULT_FACING as DEFAULT_FACING,
    facing_toward as facing_toward,
    movement_facings as movement_facings,
)
from app.domain.battle_facing import (
    validate_visual_state as validate_visual_state,
)
