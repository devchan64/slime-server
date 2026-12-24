"""플레이어별 반복 정찰 이력. 성공·맵 이탈·다른 생존 개체에서 초기화한다."""
from typing import Annotated
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator


class ScoutingRepeatRecord(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', frozen=True)
    mapId: Annotated[str, Field(min_length=1)]
    monsterInstanceId: str
    failedAttempts: Annotated[int, Field(ge=1)]

    @model_validator(mode='after')
    def validate_scouting_instance_identity(self):
        if str(UUID(self.monsterInstanceId)) != self.monsterInstanceId:
            raise ValueError('정찰 대상은 정규 UUID 생존 개체 ID여야 합니다.')
        return self


SCOUTING_HISTORY_RECORD_ADAPTER = TypeAdapter(dict[str, ScoutingRepeatRecord])


def read_scouting_repeat_attempts(current_player_record, current_map_identifier, current_monster_slot, current_monster_instance):
    current_history_records = SCOUTING_HISTORY_RECORD_ADAPTER.validate_python(current_player_record.get('scoutingRepeatHistory', {}), strict=True)
    current_target_record = current_history_records.get(current_monster_slot)
    if (current_target_record is None or current_target_record.mapId != current_map_identifier
            or current_target_record.monsterInstanceId != current_monster_instance):
        return 0
    return current_target_record.failedAttempts


def record_scouting_attempt_result(current_player_record, current_map_identifier, current_monster_slot, current_monster_instance, current_attempt_succeeded):
    """검증·추첨을 마친 새 명령만 호출한다. 영수증 재전송은 이 함수에 진입하지 않는다."""
    if type(current_attempt_succeeded) is not bool:
        raise ValueError('정찰 성공 여부는 불리언이어야 합니다.')
    if not isinstance(current_monster_slot, str) or not current_monster_slot:
        raise ValueError('정찰 배치 슬롯 ID가 필요합니다.')
    current_previous_attempts = read_scouting_repeat_attempts(current_player_record, current_map_identifier,
        current_monster_slot, current_monster_instance)
    current_next_record = ScoutingRepeatRecord(mapId=current_map_identifier, monsterInstanceId=current_monster_instance,
        failedAttempts=current_previous_attempts + 1)
    current_history_records = SCOUTING_HISTORY_RECORD_ADAPTER.validate_python(current_player_record.get('scoutingRepeatHistory', {}), strict=True)
    current_updated_history = {current_slot_identifier:current_history_entry.model_dump()
        for current_slot_identifier,current_history_entry in current_history_records.items()
        if current_history_entry.mapId == current_map_identifier and current_slot_identifier != current_monster_slot}
    if not current_attempt_succeeded:
        current_updated_history[current_monster_slot] = current_next_record.model_dump()
    if current_updated_history:
        current_player_record['scoutingRepeatHistory'] = current_updated_history
    else:
        current_player_record.pop('scoutingRepeatHistory', None)


def clear_scouting_repeat_history(current_player_record):
    current_player_record.pop('scoutingRepeatHistory', None)
