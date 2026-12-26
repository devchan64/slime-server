"""기존 호출 경로를 유지한다. 새 코드는 소유 모듈에서 직접 가져온다."""

from app.domain.player_precision import (
    ATTRIBUTE_PRECISION_POLICY_VERSION as ATTRIBUTE_PRECISION_POLICY_VERSION,
    ATTRIBUTE_POINT_FRACTION_SCALE as ATTRIBUTE_POINT_FRACTION_SCALE,
    PLAYER_ATTRIBUTE_FIELD_NAMES as PLAYER_ATTRIBUTE_FIELD_NAMES,
    capture_attribute_precision as capture_attribute_precision,
    read_attribute_hundredths as read_attribute_hundredths,
    GROWTH_COST_DIVISOR as GROWTH_COST_DIVISOR,
    growth_cost as growth_cost,
)
