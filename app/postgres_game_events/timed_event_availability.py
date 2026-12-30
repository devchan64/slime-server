"""확정된 시즌·랜덤 의뢰의 기간과 일별 노출 원장. 수령·지급은 별도 전이다."""
from datetime import datetime, time as datetime_time, timedelta
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo
import secrets

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator
from app.domain import world_season
from psycopg.types.json import Jsonb
from .content import read_catalog as read_yaml
from .facility_access import CITIZENSHIP_TIME_ADAPTER

TIMED_EVENT_POLICY_PATH = Path(__file__).resolve().parents[2] / 'ledger/events/timed-policy.yaml'
RANDOM_EVENT_CONTENT_ID = 'random-packing-shortfall'
SEASON_EVENT_CONTENT_ID = 'season-waterway-samples'
RANDOM_EVENT_CALENDAR_ZONE = ZoneInfo('Asia/Seoul')


class StrictAvailabilityRecord(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', frozen=True)


class ScheduledSeasonEvent(StrictAvailabilityRecord):
    seasonId: Annotated[str, Field(min_length=1, pattern=r'^\S+$')]
    startsAt: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    endsAt: Annotated[float, Field(ge=0, allow_inf_nan=False)]

    @model_validator(mode='after')
    def validate_season_window_order(self):
        if self.endsAt <= self.startsAt:
            raise ValueError('시즌 의뢰는 시작보다 늦은 명시적 종료 시각이 필요합니다.')
        return self


class TimedEventPolicy(StrictAvailabilityRecord):
    version: Literal[1]
    randomTimeZone: Literal['Asia/Seoul']
    randomExposurePercent: Literal[30]
    randomDeliverySeconds: Literal[86400]
    seasonGraceSeconds: Literal[86400]
    seasonSchedules: list[ScheduledSeasonEvent]

    @model_validator(mode='after')
    def validate_unique_season_schedules(self):
        if len({current_season_entry.seasonId for current_season_entry in self.seasonSchedules}) != len(self.seasonSchedules):
            raise ValueError('시즌 의뢰 일정의 시즌 ID가 중복되었습니다.')
        # 서로 다른 시즌의 전달 유예는 겹칠 수 있다. 신규 수령 구간은 겹치지 않는다.
        current_ordered_schedules = sorted(self.seasonSchedules, key=lambda current_season_entry: current_season_entry.startsAt)
        if any(current_previous_season.endsAt > current_next_season.startsAt
               for current_previous_season, current_next_season in zip(current_ordered_schedules, current_ordered_schedules[1:])):
            raise ValueError('시즌 의뢰의 신규 수령 기간이 겹쳤습니다.')
        return self


TIMED_EVENT_POLICY = TimedEventPolicy.model_validate(read_yaml(TIMED_EVENT_POLICY_PATH))


def calculate_random_event_window(current_server_timestamp):
    current_validated_timestamp = CITIZENSHIP_TIME_ADAPTER.validate_python(current_server_timestamp)
    current_local_calendar_day = datetime.fromtimestamp(current_validated_timestamp, RANDOM_EVENT_CALENDAR_ZONE).date()
    current_period_start = datetime.combine(current_local_calendar_day, datetime_time.min, RANDOM_EVENT_CALENDAR_ZONE)
    current_period_end = current_period_start + timedelta(days=1)
    return current_local_calendar_day.isoformat(), current_period_start.timestamp(), current_period_end.timestamp()


class RandomEventOccurrence(StrictAvailabilityRecord):
    playerId: Annotated[str, Field(min_length=1, pattern=r'^\S+$')]
    periodDate: Annotated[str, Field(pattern=r'^\d{4}-\d{2}-\d{2}$')]
    policyVersion: Literal[1]
    periodStartsAt: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    periodEndsAt: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    generatedAt: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    eventId: Literal['random-packing-shortfall'] | None

    @model_validator(mode='after')
    def validate_random_occurrence_window(self):
        current_expected_window = calculate_random_event_window(self.generatedAt)
        if (self.periodDate, self.periodStartsAt, self.periodEndsAt) != current_expected_window:
            raise ValueError('랜덤 의뢰 노출 기록의 한국 날짜·기간이 생성 시각과 다릅니다.')
        return self


RANDOM_OCCURRENCE_RECORD_ADAPTER = TypeAdapter(dict[str, RandomEventOccurrence])


def read_random_event_occurrences(current_player_data, current_player_identifier):
    current_occurrence_records = RANDOM_OCCURRENCE_RECORD_ADAPTER.validate_python(
        current_player_data.get('randomEventOccurrences', {}), strict=True)
    for current_period_identifier, current_occurrence_record in current_occurrence_records.items():
        if (current_occurrence_record.playerId != current_player_identifier
                or current_period_identifier != current_occurrence_record.periodDate):
            raise ValueError('랜덤 의뢰 노출 원장의 플레이어 또는 날짜 키가 다릅니다.')
    return current_occurrence_records


def create_random_event_occurrence(current_player_identifier, current_server_timestamp):
    current_period_date, current_period_start, current_period_end = calculate_random_event_window(current_server_timestamp)
    current_exposure_draw = secrets.randbelow(100)
    return RandomEventOccurrence(playerId=current_player_identifier, periodDate=current_period_date,
        policyVersion=TIMED_EVENT_POLICY.version, periodStartsAt=current_period_start, periodEndsAt=current_period_end,
        generatedAt=current_server_timestamp,
        eventId=RANDOM_EVENT_CONTENT_ID if current_exposure_draw < TIMED_EVENT_POLICY.randomExposurePercent else None)


def store_random_event_occurrence(current_database_connection, current_player_identifier):
    """호출자가 인증·NPC 접근·상위 트랜잭션을 소유한다. 미노출도 영속 저장한다."""
    current_player_record = current_database_connection.execute(
        'SELECT data FROM game.players WHERE id=%s FOR UPDATE', (current_player_identifier,)).fetchone()
    if current_player_record is None:
        raise ValueError('랜덤 의뢰를 조회할 플레이어가 없습니다.')
    current_server_timestamp = current_database_connection.execute(
        'SELECT extract(epoch FROM statement_timestamp())::double precision AS observed_at').fetchone()['observed_at']
    current_player_data = current_player_record['data']
    current_occurrence_records = read_random_event_occurrences(current_player_data, current_player_identifier)
    current_period_date, _, _ = calculate_random_event_window(current_server_timestamp)
    if current_period_date in current_occurrence_records:
        return current_occurrence_records[current_period_date].model_dump()
    if not world_season.allows(current_player_data, current_server_timestamp, random_offer=True):
        return None
    current_created_occurrence = create_random_event_occurrence(current_player_identifier, current_server_timestamp)
    current_player_data.setdefault('randomEventOccurrences', {})[current_period_date] = current_created_occurrence.model_dump()
    current_database_connection.execute('UPDATE game.players SET data=%s WHERE id=%s',
        (Jsonb(current_player_data), current_player_identifier))
    # 노출은 의뢰 수령·활동 갱신·재화 변경이 아니다. 플레이어 버전도 올리지 않는다.
    return current_created_occurrence.model_dump()


def calculate_random_delivery_deadline(current_occurrence_record, current_acceptance_timestamp):
    current_validated_timestamp = CITIZENSHIP_TIME_ADAPTER.validate_python(current_acceptance_timestamp)
    if not isinstance(current_occurrence_record, RandomEventOccurrence):
        raise ValueError('검증된 랜덤 의뢰 노출 기록이 필요합니다.')
    if (current_occurrence_record.eventId is None or not
            current_occurrence_record.generatedAt <= current_validated_timestamp < current_occurrence_record.periodEndsAt):
        raise ValueError('노출되지 않았거나 수령 기한이 지난 랜덤 의뢰입니다.')
    return current_validated_timestamp + TIMED_EVENT_POLICY.randomDeliverySeconds


def list_scheduled_event_windows(current_server_timestamp, *, current_availability_policy=TIMED_EVENT_POLICY):
    current_validated_timestamp = CITIZENSHIP_TIME_ADAPTER.validate_python(current_server_timestamp)
    return [dict(seasonId=current_season_entry.seasonId, eventId=SEASON_EVENT_CONTENT_ID,
                 startsAt=current_season_entry.startsAt, endsAt=current_season_entry.endsAt,
                 deliveryDeadline=current_season_entry.endsAt + current_availability_policy.seasonGraceSeconds)
            for current_season_entry in current_availability_policy.seasonSchedules
            if current_season_entry.startsAt <= current_validated_timestamp < current_season_entry.endsAt]
