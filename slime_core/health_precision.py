"""기존 호출 경로를 유지한다. 새 코드는 소유 모듈에서 직접 가져온다."""

from app.domain.health_precision import (
    HEALTH_POINT_FRACTION_SCALE as HEALTH_POINT_FRACTION_SCALE,
    HEALTH_PRECISION_POLICY_VERSION as HEALTH_PRECISION_POLICY_VERSION,
    HEALTH_PRECISION_FIELD_NAMES as HEALTH_PRECISION_FIELD_NAMES,
    read_health_hundredths as read_health_hundredths,
    write_health_hundredths as write_health_hundredths,
    change_health_hundredths as change_health_hundredths,
    capture_health_precision as capture_health_precision,
    display_health_ceiling as display_health_ceiling,
)
