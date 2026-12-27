"""기간 의뢰의 고정 콘텐츠·노출·수령·완료 원장 계약."""
from . import event_actions
from pathlib import Path
from typing import Annotated, Literal
from pydantic import Field, TypeAdapter, model_validator
from .event_actions import (
    EVENT_ACCEPTED, EVENT_COMPLETED, EVENT_EXPIRED,
)
from .content import read_catalog
from .main_event_catalog import (StrictEventDefinition, MainEventObjective, MainEventReward,
    MainEventDialogue, MainEventEnglishText)
from .content import CityCatalogIdentifier, CityCatalogDisplayName
from .content import NPC_DEFINITION_CATALOG

TIMED_EVENT_CONTENT_PATH = Path(__file__).resolve().parents[2] / 'ledger/events/timed-content.yaml'
TIMED_EVENT_DELIVERY_SECONDS = 86400


class TimedEventDefinition(StrictEventDefinition):
    eventId: CityCatalogIdentifier
    version: Annotated[int, Field(ge=1)]
    type: event_actions.TimedEventType
    title: CityCatalogDisplayName
    giverNpcId: CityCatalogIdentifier
    receiverNpcId: CityCatalogIdentifier
    objective: MainEventObjective
    reward: MainEventReward
    dialogue: MainEventDialogue
    english: MainEventEnglishText

    @model_validator(mode='after')
    def validate_timed_event_participants(self):
        if self.giverNpcId not in NPC_DEFINITION_CATALOG.npcs or self.receiverNpcId not in NPC_DEFINITION_CATALOG.npcs:
            raise ValueError('기간 의뢰의 NPC가 등록되지 않았습니다.')
        return self


class TimedEventCatalog(StrictEventDefinition):
    version: Literal[1]
    events: dict[CityCatalogIdentifier, TimedEventDefinition]

    @model_validator(mode='after')
    def validate_timed_catalog_identifiers(self):
        if set(self.events) != {'random-packing-shortfall', 'season-waterway-samples'}:
            raise ValueError('승인된 기간 의뢰 두 종류만 등록해야 합니다.')
        for current_event_identifier, current_event_definition in self.events.items():
            if current_event_identifier != current_event_definition.eventId or not current_event_identifier.startswith(current_event_definition.type + '-'):
                raise ValueError('기간 의뢰의 키·ID·종류가 다릅니다.')
        return self


TIMED_EVENT_DEFINITION_CATALOG = TimedEventCatalog.model_validate(read_catalog(TIMED_EVENT_CONTENT_PATH))


class TimedEventOffer(StrictEventDefinition):
    offerId: Annotated[str, Field(min_length=1, max_length=250)]
    playerId: Annotated[str, Field(min_length=1)]
    periodId: Annotated[str, Field(min_length=1, pattern=r'^[a-zA-Z0-9_-]+$')]
    policyVersion: Literal[1]
    definitionSnapshot: TimedEventDefinition
    startsAt: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    endsAt: Annotated[float, Field(ge=0, allow_inf_nan=False)]

    @model_validator(mode='after')
    def validate_timed_offer_identity(self):
        if (self.endsAt <= self.startsAt or self.offerId != f'{self.definitionSnapshot.type}:{self.periodId}:{self.definitionSnapshot.eventId}'):
            raise ValueError('기간 의뢰 노출의 식별자 또는 기간이 올바르지 않습니다.')
        return self


class TimedEventProgress(StrictEventDefinition):
    offerSnapshot: TimedEventOffer
    acceptedAt: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    deliveryDeadline: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    completedAt: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    consumedMaterials: dict[CityCatalogIdentifier, Annotated[int, Field(ge=1)]] = Field(default_factory=dict)
    coinsGranted: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode='after')
    def validate_timed_completion_receipt(self):
        current_offer_snapshot = self.offerSnapshot
        current_event_definition = current_offer_snapshot.definitionSnapshot
        current_deadline_base = self.acceptedAt if current_event_definition.type == event_actions.RANDOM_EVENT else current_offer_snapshot.endsAt
        if (not current_offer_snapshot.startsAt <= self.acceptedAt < current_offer_snapshot.endsAt
                or self.deliveryDeadline != current_deadline_base + TIMED_EVENT_DELIVERY_SECONDS):
            raise ValueError('기간 의뢰의 수령 또는 전달 마감 시각이 올바르지 않습니다.')
        if self.completedAt is None:
            if self.consumedMaterials or self.coinsGranted:
                raise ValueError('미완료 기간 의뢰에 지급 기록이 있습니다.')
        elif (not self.acceptedAt <= self.completedAt < self.deliveryDeadline
              or self.coinsGranted != current_event_definition.reward.moneyP
              or self.consumedMaterials != {current_item_entry.itemId: current_item_entry.quantity for current_item_entry in current_event_definition.objective.items}):
            raise ValueError('기간 의뢰 완료 원장이 수령 조건과 다릅니다.')
        return self


TIMED_OFFER_RECORD_ADAPTER = TypeAdapter(dict[str, TimedEventOffer])
TIMED_PROGRESS_RECORD_ADAPTER = TypeAdapter(dict[str, TimedEventProgress])


def read_timed_event_records(current_player_data, current_player_identifier):
    current_offer_records = TIMED_OFFER_RECORD_ADAPTER.validate_python(current_player_data.get('timedEventOffers', {}), strict=True)
    current_progress_records = TIMED_PROGRESS_RECORD_ADAPTER.validate_python(current_player_data.get('timedEvents', {}), strict=True)
    for current_offer_identifier, current_offer_record in current_offer_records.items():
        if current_offer_identifier != current_offer_record.offerId or current_offer_record.playerId != current_player_identifier:
            raise ValueError('기간 의뢰 노출의 소유자 또는 키가 다릅니다.')
    for current_offer_identifier, current_progress_record in current_progress_records.items():
        if current_offer_records.get(current_offer_identifier) != current_progress_record.offerSnapshot:
            raise ValueError('기간 의뢰의 수령 원본과 노출 원본이 다릅니다.')
    return current_offer_records, current_progress_records


def project_timed_event_status(current_progress_record, current_server_timestamp):
    if current_progress_record.completedAt is not None:
        return EVENT_COMPLETED
    return EVENT_ACCEPTED if current_server_timestamp < current_progress_record.deliveryDeadline else EVENT_EXPIRED
