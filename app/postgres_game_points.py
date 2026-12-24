"""필드포인트: 서버 시각 기반 회복."""
from datetime import datetime
import math

FP_MAX = 1000
FP_PER_MINUTE = 1
FIELD_POINT_PRECISION_VERSION = 2
FIELD_POINT_FRACTION_SCALE = 100


def initialize(data, now):
    keys = {'fp', 'fpUpdatedAt', 'fpLoginDate'}
    present = keys.intersection(data)
    if not present:
        if 'fpPrecisionPolicyVersion' in data or 'fpFractionHundredths' in data:
            raise ValueError('필드포인트 정밀도 정보에 원본 잔고가 없습니다.')
        data.update(fp=0, fpUpdatedAt=now, fpLoginDate=None,
                    fpPrecisionPolicyVersion=FIELD_POINT_PRECISION_VERSION, fpFractionHundredths=0)
        return True
    if present != keys or type(data['fp']) is not int or data['fp'] > FP_MAX:
        raise ValueError('필드포인트 저장 상태가 올바르지 않습니다.')
    validate_field_point_precision(data)
    if type(data['fpUpdatedAt']) not in (int, float) or not math.isfinite(data['fpUpdatedAt']) or data['fpUpdatedAt'] < 0:
        raise ValueError('필드포인트 회복 시각이 올바르지 않습니다.')
    if data['fpLoginDate'] is not None:
        datetime.strptime(data['fpLoginDate'], '%Y-%m-%d')
    return False


def validate_field_point_precision(current_player_record):
    """fp는 수학적 내림값, 잔여분은 0~99이며 원본은 fp*100+잔여분이다."""
    current_precision_fields={'fpPrecisionPolicyVersion','fpFractionHundredths'}
    current_present_fields=current_precision_fields.intersection(current_player_record)
    if not current_present_fields:
        return
    if current_present_fields!=current_precision_fields or type(current_player_record['fpPrecisionPolicyVersion']) is not int or current_player_record['fpPrecisionPolicyVersion']!=FIELD_POINT_PRECISION_VERSION:
        raise ValueError('필드포인트 정밀도 정책이 올바르지 않습니다.')
    current_fraction_value=current_player_record['fpFractionHundredths']
    if type(current_fraction_value) is not int or not 0<=current_fraction_value<FIELD_POINT_FRACTION_SCALE:
        raise ValueError('필드포인트 소수 잔여분은 0~99 정수여야 합니다.')
    if current_player_record['fp']==FP_MAX and current_fraction_value:
        raise ValueError('필드포인트 원본 잔고가 상한을 초과합니다.')


def clear_capped_point_fraction(current_player_record):
    if current_player_record['fp']==FP_MAX and 'fpFractionHundredths' in current_player_record:
        current_player_record['fpFractionHundredths']=0


def recover(data, now):
    if type(now) not in (int, float) or not math.isfinite(now) or now < 0:
        raise ValueError('필드포인트 서버 시각이 올바르지 않습니다.')
    changed = initialize(data, now)
    minutes = int(max(0, now-data['fpUpdatedAt']) // 60)
    if not minutes:
        return changed
    data['fp'] = min(FP_MAX, data['fp'] + minutes*FP_PER_MINUTE)
    clear_capped_point_fraction(data)
    data['fpUpdatedAt'] = now if data['fp'] == FP_MAX else data['fpUpdatedAt']+minutes*60
    return True
