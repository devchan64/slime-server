"""종류를 합산하는 미완료 의뢰 한도. 도시 전달은 FP를 소비하지 않는다."""
from . import event_actions
from pathlib import Path
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator
from .content import read_catalog

QUEST_POLICY_CONFIG_PATH = Path(__file__).resolve().parents[2]/'ledger/events/quest-policy.yaml'


class QuestAcceptancePolicy(BaseModel):
    model_config = ConfigDict(strict=True,extra='forbid',frozen=True)
    version: Literal[1]
    cityDeliveryFpCost: Annotated[int,Field(ge=0,le=0)]
    maximumAcceptedCount: Annotated[int,Field(ge=1)]


QUEST_ACCEPTANCE_POLICY = QuestAcceptancePolicy.model_validate(read_catalog(QUEST_POLICY_CONFIG_PATH))


class AdditionalEventProgress(BaseModel):
    model_config = ConfigDict(strict=True,extra='forbid',frozen=True)
    playerId: Annotated[str,Field(min_length=1)]
    eventId: Annotated[str,Field(min_length=1)]
    type: event_actions.TimedEventType
    acceptedAt: Annotated[float,Field(ge=0,allow_inf_nan=False)]
    completedAt: Annotated[float,Field(ge=0,allow_inf_nan=False)] | None

    @model_validator(mode='after')
    def validate_event_completion_order(self):
        if self.completedAt is not None and self.completedAt < self.acceptedAt:
            raise ValueError('의뢰 완료 시각이 수령 시각보다 빠릅니다.')
        return self


ADDITIONAL_EVENT_RECORDS = TypeAdapter(dict[Annotated[str,Field(min_length=1)],AdditionalEventProgress])


def count_accepted_quests(current_player_data,current_player_identifier,*,current_server_timestamp=None):
    from .main_records import MAIN_PROGRESS_RECORD_ADAPTER
    from .training_records import GuildTrainingProgress
    current_progress_records = MAIN_PROGRESS_RECORD_ADAPTER.validate_python(current_player_data.get('mainEvents',{}),strict=True)
    current_accepted_count = 0
    for current_event_identifier,current_progress_record in current_progress_records.items():
        if current_event_identifier != current_progress_record.definitionSnapshot.eventId or current_progress_record.playerId != current_player_identifier:
            raise ValueError('의뢰 한도 집계의 주체 또는 ID가 다릅니다.')
        current_accepted_count += current_progress_record.completedAt is None
    if 'guildTraining' in current_player_data:
        current_training_progress = GuildTrainingProgress.model_validate(current_player_data['guildTraining'])
        if current_training_progress.eventId in current_progress_records:
            raise ValueError('입문 수업의 메인 의뢰 기록이 중복되었습니다.')
        current_accepted_count += current_training_progress.completedAt is None
    current_additional_records = ADDITIONAL_EVENT_RECORDS.validate_python(current_player_data.get('eventInstances',{}),strict=True)
    for current_additional_record in current_additional_records.values():
        if current_additional_record.playerId != current_player_identifier:
            raise ValueError('시즌·랜덤 의뢰의 소유 플레이어가 다릅니다.')
        current_accepted_count += current_additional_record.completedAt is None
    if current_player_data.get('timedEvents'):
        from .facility_access import CITIZENSHIP_TIME_ADAPTER
        from .timed_event_records import read_timed_event_records, project_timed_event_status
        current_validated_timestamp = CITIZENSHIP_TIME_ADAPTER.validate_python(current_server_timestamp)
        _, current_timed_records = read_timed_event_records(current_player_data, current_player_identifier)
        current_accepted_count += sum(project_timed_event_status(current_timed_record, current_validated_timestamp) == event_actions.EVENT_ACCEPTED
            for current_timed_record in current_timed_records.values())
    from .refining_mission_records import read_refining_mission_records
    current_refining_records = read_refining_mission_records(current_player_data,current_player_identifier)
    current_accepted_count += sum(current_mission_record['status']==event_actions.MISSION_ACTIVE for current_mission_record in current_refining_records.values())
    return current_accepted_count


def require_quest_capacity(current_player_data,current_player_identifier,*,current_server_timestamp=None):
    if count_accepted_quests(current_player_data,current_player_identifier,current_server_timestamp=current_server_timestamp) >= QUEST_ACCEPTANCE_POLICY.maximumAcceptedCount:
        raise ValueError(f'미완료 의뢰는 종류를 합쳐 최대 {QUEST_ACCEPTANCE_POLICY.maximumAcceptedCount}개까지 수령할 수 있습니다.')
