"""휴식 조회와 정산이 공유하는 규칙. DB 저장은 호출자가 담당한다."""

from slime_engine.recovery import recovery_window

from app import rule_codes
from app.domain import world_gear
from app.rule_errors import require
from app.domain import game_states
from app.domain.health_precision import read_health_hundredths, write_health_hundredths
from app.domain.player_precision import read_attribute_hundredths
from app.domain.vitality import (
    PENDING as PENDING,
    SOLO_RECOVERY_AT,
    SETTLED_AT as SETTLED_AT,
    elapsed_rest_minutes,
    maximum_health,
    reached_recovery_threshold,
    recovery_hundredths,
    rest_deadline,
)

BATTLE_ID = "battleId"
MAP_ID = "lastMapId"
POSITION = "position"
BODY = "body"
MODE = "mode"
STARTED_AT = "fieldRestStartedAt"
TOWN_MAP_ID = "townRecoveryMapId"
LAST_ACTIVITY = "lastUserActivityAt"
LAST_SEEN = "seen"
PLAYER_DATA = "data"


def start_field_recovery(data: dict, field: dict, now: float) -> None:
    """패배 회복과 속도가 같을 때만 미정산 초를 휴식으로 이어 받는다."""
    if SETTLED_AT in data:
        return
    start = now
    if data.get(PENDING) and SOLO_RECOVERY_AT in data:
        body = read_attribute_hundredths(data, BODY)
        if recovery_hundredths(body, field, data[POSITION]) == body:
            start = data[SOLO_RECOVERY_AT]
    data[SETTLED_AT] = start


def player_rest_deadline(player: dict) -> float:
    seen = player[LAST_SEEN]
    return rest_deadline(seen, player[PLAYER_DATA].get(LAST_ACTIVITY, seen))


def _unpaid_start(health: dict, start: float) -> float:
    """구판에서 패배 회복이 먼저 지급된 구간은 조회와 저장 모두 제외한다."""
    if health.get(PENDING):
        return max(start, health.get(SOLO_RECOVERY_AT, start))
    return start


def rested(health: dict, player: dict, now: float, fields: dict) -> dict:
    """기존 휴식 기록은 마지막 활동과 접속 기한까지만 읽기용 사본에 반영한다."""
    start = health.get(SETTLED_AT)
    if start is None or health.get(BATTLE_ID):
        return health
    data = player[PLAYER_DATA]
    minutes = elapsed_rest_minutes(_unpaid_start(health, start), now, player_rest_deadline(player))
    if not minutes:
        return health
    return _rested_copy(health, data, fields, minutes)


def _rested_copy(health: dict, data: dict, fields: dict, minutes: int) -> dict:
    location = health.get(MAP_ID, data.get(MAP_ID))
    position = health.get(POSITION, data.get(POSITION))
    field = fields.get(location)
    require(field and position, rule_codes.INVALID_STATE, "휴식 위치를 확인하세요.")
    body = read_attribute_hundredths(health, BODY)
    maximum = maximum_health(body)
    result = health.copy()
    bonus = world_gear.camp_bonus(data, field) if data.get(STARTED_AT) is not None else 0
    write_health_hundredths(
        result,
        read_health_hundredths(health) + minutes * (recovery_hundredths(body, field, position) + bonus),
        maximum,
    )
    if reached_recovery_threshold(result, maximum):
        result[PENDING] = False
    return result


def settle(player: dict, fields: dict, now: float) -> bool:
    """실제 회복분과 정산 시각을 함께 갱신한다. 기한 초과 시 휴식 표식을 지운다."""
    data = player[PLAYER_DATA]
    start = data.get(SETTLED_AT)
    if start is None:
        return False
    start = _unpaid_start(data, start)
    synchronized = data[SETTLED_AT] != start
    data[SETTLED_AT] = start
    cutoff = player_rest_deadline(player)
    window = recovery_window(start, now, deadline=cutoff)
    if window.minutes and not data.get(BATTLE_ID):
        data.update(_rested_copy(data, data, fields, window.minutes))
        data[SETTLED_AT] = window.settled_at
        if SOLO_RECOVERY_AT in data:
            if data.get(PENDING):
                data[SOLO_RECOVERY_AT] = window.settled_at
            else:
                del data[SOLO_RECOVERY_AT]
    if now > cutoff or data[MODE] != game_states.PLAYER_FIELD or data.get(BATTLE_ID):
        data.pop(STARTED_AT, None)
        data.pop(SETTLED_AT, None)
        data.pop(TOWN_MAP_ID, None)
        return True
    return synchronized or window.minutes > 0
