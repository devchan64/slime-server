"""플레이어와 동료의 체력 한도, 필드 휴식의 시간·위치 규칙."""

from slime_engine.health import HealthState
from slime_engine.recovery import SECONDS_PER_MINUTE as SECONDS_PER_MINUTE, recovery_window
from .battle_stats import BODY
from .health_precision import HEALTH_POINT_FRACTION_SCALE, read_health_hundredths, write_health_hundredths
from slime_engine.costs import attribute_limit
from slime_engine.field_spawn import SAFE_RADIUS as SAFE_RADIUS, START_POINT as START_POINT, in_safe_zone
from .player_precision import ATTRIBUTE_POINT_FRACTION_SCALE, read_attribute_hundredths

BASE_HEALTH = 5
HEALTH_PER_BODY = 5
PRESENCE_GRACE_SECONDS = 30
ACTIVITY_LIMIT_SECONDS = 300
PENDING = "healthRecoveryPending"
SOLO_RECOVERY_AT = "soloRecoveryAt"
SETTLED_AT = "fieldRestSettledAt"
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


def player_health(data: dict) -> HealthState:
    """공개 상태 조회와 회복 가능 여부를 같은 실제 HP로 판정한다."""
    maximum = maximum_health(read_attribute_hundredths(data, BODY))
    return HealthState(read_health_hundredths(data), maximum)


def reached_recovery_threshold(health: dict, maximum: int) -> bool:
    return read_health_hundredths(health) * 2 >= maximum * HEALTH_POINT_FRACTION_SCALE


def rest_deadline(last_seen: float, last_activity: float) -> float:
    return min(last_seen + PRESENCE_GRACE_SECONDS, last_activity + ACTIVITY_LIMIT_SECONDS)


def elapsed_rest_minutes(start: float, now: float, deadline: float) -> int:
    return recovery_window(start, now, deadline=deadline).minutes


def recover_offline_health(health: dict, minutes: int) -> bool:
    """완료된 분마다 신체 수치만큼 회복하고, 최대 HP의 절반에 도달하면 대기를 해제한다."""
    body = read_attribute_hundredths(health, BODY)
    maximum = maximum_health(body)
    write_health_hundredths(health, read_health_hundredths(health) + minutes * body, maximum)
    recovered = reached_recovery_threshold(health, maximum)
    if recovered:
        health[PENDING] = False
    return recovered


def recovery_hundredths(body: int, field: dict, position: dict) -> int:
    """분당 회복량도 0.01 HP 단위다. 안전 지대 경계는 내부에 포함한다."""
    spawn = field[SPAWN]
    safe = in_safe_zone(position, spawn)
    return body * (SAFE_ZONE_MULTIPLIER if safe else 1)
