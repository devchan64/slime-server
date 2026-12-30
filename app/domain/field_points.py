"""필드포인트: 서버 시각 기반 회복."""

import math
from datetime import datetime

from slime_engine.recovery import SECONDS_PER_MINUTE

BALANCE = "fp"
UPDATED_AT = "fpUpdatedAt"
LOGIN_DATE = "fpLoginDate"
FRACTION = "fpFractionHundredths"
PRECISION_VERSION = "fpPrecisionPolicyVersion"
LOGIN_DATE_FORMAT = "%Y-%m-%d"
DAILY_POINTS = 400
FP_MAX = 1000
MINUTES_PER_FP = 3
RECOVERY_SECONDS = MINUTES_PER_FP * SECONDS_PER_MINUTE
FP_PER_MINUTE = 1 / MINUTES_PER_FP
FIELD_POINT_PRECISION_VERSION = 2
FIELD_POINT_FRACTION_SCALE = 100


def initialize(data, now):
    keys = {BALANCE, UPDATED_AT, LOGIN_DATE}
    present = keys.intersection(data)
    if not present:
        if PRECISION_VERSION in data or FRACTION in data:
            raise ValueError("필드포인트 정밀도 정보에 원본 잔고가 없습니다.")
        data.update(
            fp=0,
            fpUpdatedAt=now,
            fpLoginDate=None,
            fpPrecisionPolicyVersion=FIELD_POINT_PRECISION_VERSION,
            fpFractionHundredths=0,
        )
        return True
    if present != keys or type(data[BALANCE]) is not int or data[BALANCE] > FP_MAX:
        raise ValueError("필드포인트 저장 상태가 올바르지 않습니다.")
    validate_field_point_precision(data)
    if (
        type(data[UPDATED_AT]) not in (int, float)
        or not math.isfinite(data[UPDATED_AT])
        or data[UPDATED_AT] < 0
    ):
        raise ValueError("필드포인트 회복 시각이 올바르지 않습니다.")
    if data[LOGIN_DATE] is not None:
        datetime.strptime(data[LOGIN_DATE], LOGIN_DATE_FORMAT)
    return False


def validate_field_point_precision(current_player_record):
    """fp는 수학적 내림값, 잔여분은 0~99이며 원본은 fp*100+잔여분이다."""
    current_precision_fields = {PRECISION_VERSION, FRACTION}
    current_present_fields = current_precision_fields.intersection(current_player_record)
    if not current_present_fields:
        return
    if (
        current_present_fields != current_precision_fields
        or type(current_player_record[PRECISION_VERSION]) is not int
        or current_player_record[PRECISION_VERSION] != FIELD_POINT_PRECISION_VERSION
    ):
        raise ValueError("필드포인트 정밀도 정책이 올바르지 않습니다.")
    current_fraction_value = current_player_record[FRACTION]
    if (
        type(current_fraction_value) is not int
        or not 0 <= current_fraction_value < FIELD_POINT_FRACTION_SCALE
    ):
        raise ValueError("필드포인트 소수 잔여분은 0~99 정수여야 합니다.")
    if current_player_record[BALANCE] == FP_MAX and current_fraction_value:
        raise ValueError("필드포인트 원본 잔고가 상한을 초과합니다.")


def clear_capped_point_fraction(current_player_record):
    if current_player_record[BALANCE] == FP_MAX and FRACTION in current_player_record:
        current_player_record[FRACTION] = 0


def recover(data, now):
    if type(now) not in (int, float) or not math.isfinite(now) or now < 0:
        raise ValueError("필드포인트 서버 시각이 올바르지 않습니다.")
    changed = initialize(data, now)
    if data[BALANCE] == FP_MAX and now > data[UPDATED_AT]:
        # 상한에서 대기한 시간은 다음 소비 직후의 회복에 쓰지 않는다.
        data[UPDATED_AT] = now
        return True
    elapsed = int((now - data[UPDATED_AT]) // RECOVERY_SECONDS)
    if elapsed <= 0:
        return changed
    credit_points(data, elapsed, now)
    if data[BALANCE] < FP_MAX:
        data[UPDATED_AT] += elapsed * RECOVERY_SECONDS
    return True


def credit_points(data: dict, amount: int, now: float) -> None:
    """상한에 닿을 때만 잔여분과 미사용 회복 시간을 모두 버린다."""
    data[BALANCE] = min(FP_MAX, data[BALANCE] + amount)
    clear_capped_point_fraction(data)
    if data[BALANCE] == FP_MAX:
        data[UPDATED_AT] = max(data[UPDATED_AT], now)


def grant_login_points(data: dict, day: str, now: float) -> None:
    """시간 회복을 먼저 반영한 뒤 서버 영업일마다 한 번 지급한다."""
    if data[LOGIN_DATE] is None or data[LOGIN_DATE] < day:
        data[LOGIN_DATE] = day
        credit_points(data, DAILY_POINTS, now)


def recovery_view(data, now):
    """조회는 사본에서 3분 단위 회복을 계산한다. 실제 잔액 정산은 기존 명령에 맡긴다."""
    view = dict(fp=data[BALANCE], fpMax=FP_MAX, fpNextChargeAt=None)
    if UPDATED_AT not in data or LOGIN_DATE not in data:
        return view
    projected = data.copy()
    recover(projected, now)
    view[BALANCE] = projected[BALANCE]
    if projected[BALANCE] < FP_MAX:
        view["fpNextChargeAt"] = projected[UPDATED_AT] + RECOVERY_SECONDS
    return view
