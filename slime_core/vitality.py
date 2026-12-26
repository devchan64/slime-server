"""기존 호출 경로를 유지한다. 새 코드는 소유 모듈에서 직접 가져온다."""

from app.domain.vitality import (
    HEALTH_POINT_FRACTION_SCALE as HEALTH_POINT_FRACTION_SCALE,
    ATTRIBUTE_POINT_FRACTION_SCALE as ATTRIBUTE_POINT_FRACTION_SCALE,
    read_health_hundredths as read_health_hundredths,
    grid_distance as grid_distance,
    BASE_HEALTH as BASE_HEALTH,
    HEALTH_PER_BODY as HEALTH_PER_BODY,
    PRESENCE_GRACE_SECONDS as PRESENCE_GRACE_SECONDS,
    ACTIVITY_LIMIT_SECONDS as ACTIVITY_LIMIT_SECONDS,
    SECONDS_PER_MINUTE as SECONDS_PER_MINUTE,
    SAFE_ZONE_MULTIPLIER as SAFE_ZONE_MULTIPLIER,
    SPAWN as SPAWN,
    START_POINT as START_POINT,
    SAFE_RADIUS as SAFE_RADIUS,
    maximum_health as maximum_health,
    starting_health as starting_health,
    reached_recovery_threshold as reached_recovery_threshold,
    rest_deadline as rest_deadline,
    elapsed_rest_minutes as elapsed_rest_minutes,
    recovery_hundredths as recovery_hundredths,
)
