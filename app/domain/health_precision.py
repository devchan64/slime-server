"""HP 정수 부분과 비공개 0.01 잔여분을 정확하게 읽고 변경한다."""
from slime_engine.health import HP_SCALE as HEALTH_POINT_FRACTION_SCALE, battle_health

HEALTH_PRECISION_POLICY_VERSION = 1
HEALTH_PRECISION_FIELD_NAMES = frozenset({'healthPrecisionPolicyVersion', 'hpFractionHundredths'})


def read_health_hundredths(current_health_record):
    current_integer_health = current_health_record.get('hp')
    if type(current_integer_health) is not int or current_integer_health < 0:
        raise ValueError('HP 정수 부분은 0 이상의 정수여야 합니다.')
    current_present_fields = HEALTH_PRECISION_FIELD_NAMES.intersection(current_health_record)
    if not current_present_fields:
        return current_integer_health * HEALTH_POINT_FRACTION_SCALE
    if current_present_fields != HEALTH_PRECISION_FIELD_NAMES:
        raise ValueError('HP 정밀도 버전과 소수 잔여분이 함께 필요합니다.')
    current_policy_version = current_health_record['healthPrecisionPolicyVersion']
    current_fraction_value = current_health_record['hpFractionHundredths']
    if type(current_policy_version) is not int or current_policy_version != HEALTH_PRECISION_POLICY_VERSION:
        raise ValueError('지원하지 않는 HP 정밀도 정책입니다.')
    if type(current_fraction_value) is not int or not 0 <= current_fraction_value < HEALTH_POINT_FRACTION_SCALE:
        raise ValueError('HP 소수 잔여분은 0~99 정수여야 합니다.')
    return current_integer_health * HEALTH_POINT_FRACTION_SCALE + current_fraction_value


def write_health_hundredths(current_health_record, current_health_hundredths, current_maximum_health):
    """모든 입력을 확인한 뒤 상한을 적용한다. 초과 회복은 비축하지 않는다."""
    if type(current_health_hundredths) is not int or current_health_hundredths < 0:
        raise ValueError('내부 HP는 0 이상의 0.01 단위 정수여야 합니다.')
    if type(current_maximum_health) is not int or current_maximum_health <= 0:
        raise ValueError('최대 HP는 양의 정수여야 합니다.')
    read_health_hundredths(current_health_record)
    current_bounded_health = min(current_health_hundredths, current_maximum_health * HEALTH_POINT_FRACTION_SCALE)
    current_integer_health, current_fraction_value = divmod(current_bounded_health, HEALTH_POINT_FRACTION_SCALE)
    if not HEALTH_PRECISION_FIELD_NAMES.intersection(current_health_record) and current_fraction_value == 0:
        current_health_record['hp'] = current_integer_health
        return
    current_health_record.update(hp=current_integer_health,
        healthPrecisionPolicyVersion=HEALTH_PRECISION_POLICY_VERSION, hpFractionHundredths=current_fraction_value)


def change_health_hundredths(current_health_record, current_health_change, current_maximum_health):
    if type(current_health_change) is not int:
        raise ValueError('HP 변화량은 0.01 단위 정수여야 합니다.')
    current_result_health = max(0, read_health_hundredths(current_health_record) + current_health_change)
    write_health_hundredths(current_health_record, current_result_health, current_maximum_health)


def capture_health_precision(current_health_record):
    read_health_hundredths(current_health_record)
    return {current_field_name: current_health_record[current_field_name]
        for current_field_name in HEALTH_PRECISION_FIELD_NAMES if current_field_name in current_health_record}


def display_health_ceiling(current_health_record):
    """GUI·채팅·공개 응답의 HP는 올림하며 내부 저장값을 변경하지 않는다."""
    return battle_health(read_health_hundredths(current_health_record)).displayed
