"""플레이어와 동료의 체력 한도, 필드 휴식의 시간·위치 규칙."""

from .health_precision import HEALTH_POINT_FRACTION_SCALE, read_health_hundredths
from slime_engine.costs import attribute_limit
from slime_engine.field_spawn import SAFE_RADIUS as SAFE_RADIUS, START_POINT as START_POINT, in_safe_zone
from .player_precision import ATTRIBUTE_POINT_FRACTION_SCALE

BASE_HEALTH = 5
HEALTH_PER_BODY = 5
PRESENCE_GRACE_SECONDS = 30
ACTIVITY_LIMIT_SECONDS = 300
SECONDS_PER_MINUTE = 60
SAFE_ZONE_MULTIPLIER = 2
SPAWN = "spawn"


def maximum_health(body_hundredths: int) -> int:
    """신체 수치의 소수 부분을 반영한 뒤 마지막에만 정수 HP로 내린다."""
    return attribute_limit(
        body_hundredths, base=BASE_HEALTH, gain_per_point=HEALTH_PER_BODY,
        units_per_point=ATTRIBUTE_POINT_FRACTION_SCALE,
    )


def starting_health(body_points: int) -> int:
    """초기 프로필과 NPC의 신체 수치는 정수 단위다."""
    return maximum_health(body_points * ATTRIBUTE_POINT_FRACTION_SCALE)


def reached_recovery_threshold(health: dict, maximum: int) -> bool:
    return read_health_hundredths(health) * 2 >= maximum * HEALTH_POINT_FRACTION_SCALE


def rest_deadline(last_seen: float, last_activity: float) -> float:
    return min(last_seen + PRESENCE_GRACE_SECONDS, last_activity + ACTIVITY_LIMIT_SECONDS)


def elapsed_rest_minutes(start: float, now: float, deadline: float) -> int:
    return max(0, int((min(now, deadline) - start) // SECONDS_PER_MINUTE))


def recovery_hundredths(body: int, field: dict, position: dict) -> int:
    """분당 회복량도 0.01 HP 단위다. 안전 지대 경계는 내부에 포함한다."""
    spawn = field[SPAWN]
    safe = in_safe_zone(position, spawn)
    return body * (SAFE_ZONE_MULTIPLIER if safe else 1)
