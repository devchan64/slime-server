"""휴식 조회와 정산이 공유하는 규칙. DB 저장은 호출자가 담당한다."""

from slime_engine.recovery import recovery_window

from app import rule_codes
from app.rule_errors import require
from app.domain import game_states
from app.domain.health_precision import read_health_hundredths, write_health_hundredths
from app.domain.player_precision import read_attribute_hundredths
from app.domain.vitality import (
    PENDING as PENDING,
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


def player_rest_deadline(player: dict) -> float:
    seen = player[LAST_SEEN]
    return rest_deadline(seen, player[PLAYER_DATA].get(LAST_ACTIVITY, seen))


def rested(health: dict, player: dict, now: float, fields: dict) -> dict:
    """기존 휴식 기록은 마지막 활동과 접속 기한까지만 읽기용 사본에 반영한다."""
    start = health.get(SETTLED_AT)
    if start is None or health.get(BATTLE_ID):
        return health
    data = player[PLAYER_DATA]
    minutes = elapsed_rest_minutes(start, now, player_rest_deadline(player))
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
    write_health_hundredths(
        result,
        read_health_hundredths(health) + minutes * recovery_hundredths(body, field, position),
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
    cutoff = player_rest_deadline(player)
    window = recovery_window(start, now, deadline=cutoff)
    if window.minutes and not data.get(BATTLE_ID):
        data.update(_rested_copy(data, data, fields, window.minutes))
        data[SETTLED_AT] = window.settled_at
    if now > cutoff or data[MODE] != game_states.PLAYER_FIELD or data.get(BATTLE_ID):
        data.pop(STARTED_AT, None)
        data.pop(SETTLED_AT, None)
        data.pop(TOWN_MAP_ID, None)
        return True
    return window.minutes > 0
