"""플레이어 기본 능력치의 정확한 0.01 단위 원본과 스냅샷."""
ATTRIBUTE_PRECISION_POLICY_VERSION = 2
ATTRIBUTE_POINT_FRACTION_SCALE = 100
PLAYER_ATTRIBUTE_FIELD_NAMES = ('body','intellect','spirit')


def capture_attribute_precision(current_player_record):
    current_precision_fields={'attributePrecisionPolicyVersion','attributeFractionHundredths'}
    current_present_fields=current_precision_fields.intersection(current_player_record)
    if not current_present_fields:
        return {}
    if current_present_fields!=current_precision_fields or type(current_player_record['attributePrecisionPolicyVersion']) is not int or current_player_record['attributePrecisionPolicyVersion']!=ATTRIBUTE_PRECISION_POLICY_VERSION:
        raise ValueError('플레이어 능력치 정밀도 정책이 올바르지 않습니다.')
    current_fraction_values=current_player_record['attributeFractionHundredths']
    current_attribute_values=current_player_record.get('attributes')
    if not isinstance(current_fraction_values,dict) or set(current_fraction_values)!=set(PLAYER_ATTRIBUTE_FIELD_NAMES) or not isinstance(current_attribute_values,dict):
        raise ValueError('능력치 소수 잔여분은 신체·지성·영성 전체가 필요합니다.')
    for current_attribute_name in PLAYER_ATTRIBUTE_FIELD_NAMES:
        if type(current_fraction_values[current_attribute_name]) is not int or not 0<=current_fraction_values[current_attribute_name]<ATTRIBUTE_POINT_FRACTION_SCALE:
            raise ValueError('능력치 소수 잔여분은 0~99 정수여야 합니다.')
        if type(current_attribute_values.get(current_attribute_name)) is not int or current_attribute_values[current_attribute_name]<1:
            raise ValueError('능력치 정수 부분은 1 이상이어야 합니다.')
    return dict(attributePrecisionPolicyVersion=ATTRIBUTE_PRECISION_POLICY_VERSION,attributeFractionHundredths=dict(current_fraction_values))


def read_attribute_hundredths(current_player_record,current_attribute_name):
    if current_attribute_name not in PLAYER_ATTRIBUTE_FIELD_NAMES:
        raise ValueError('지원하지 않는 기본 능력치입니다.')
    current_precision_record=capture_attribute_precision(current_player_record)
    current_attribute_value=current_player_record.get('attributes',{}).get(current_attribute_name)
    if type(current_attribute_value) is not int or current_attribute_value<1:
        raise ValueError('기본 능력치 정수 부분은 1 이상이어야 합니다.')
    current_fraction_value=current_precision_record['attributeFractionHundredths'][current_attribute_name] if current_precision_record else 0
    return current_attribute_value*ATTRIBUTE_POINT_FRACTION_SCALE+current_fraction_value


GROWTH_COST_DIVISOR = 4


def growth_cost(count):
    """1~20단계는 1~100, 이후에도 같은 제곱식으로 증가한다."""
    if type(count) is not int or count < 0:
        raise ValueError("성장 횟수는 0 이상의 정수여야 합니다.")
    step = count + 1
    return max(step, step * step // GROWTH_COST_DIVISOR)
