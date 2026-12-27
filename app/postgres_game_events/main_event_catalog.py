"""확정 메인 의뢰의 순서·NPC·재료 참조를 검증하는 실행 카탈로그."""
from . import event_actions
from pathlib import Path
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .content import read_catalog
from .content import CityCatalogIdentifier, CityCatalogDisplayName
from .content import NPC_DEFINITION_CATALOG
from .content import MATERIAL_DEFINITION_CATALOG

EVENT_TITLE = "title"

MAIN_EVENT_CATALOG_PATH = Path(__file__).resolve().parents[2]/'ledger/main_events/index.yaml'


class StrictEventDefinition(BaseModel):
    model_config = ConfigDict(strict=True,extra='forbid',frozen=True)


class EventMaterialRequirement(StrictEventDefinition):
    itemId: CityCatalogIdentifier
    quantity: Annotated[int,Field(ge=1)]

    @model_validator(mode='after')
    def validate_event_material_reference(self):
        if self.itemId not in MATERIAL_DEFINITION_CATALOG.materials:
            raise ValueError('메인 의뢰의 전달 재료가 등록되지 않았습니다.')
        return self


class MainEventObjective(StrictEventDefinition):
    type: Literal['deliver_items']
    items: Annotated[list[EventMaterialRequirement],Field(min_length=1)]

    @model_validator(mode='after')
    def validate_unique_delivery_materials(self):
        if len({current_material_requirement.itemId for current_material_requirement in self.items}) != len(self.items):
            raise ValueError('전달 재료 ID가 중복되었습니다.')
        return self


class MainEventReward(StrictEventDefinition):
    moneyP: Annotated[int,Field(ge=1)]


class MainEventDialogue(StrictEventDefinition):
    offer: CityCatalogDisplayName
    progress: CityCatalogDisplayName
    complete: CityCatalogDisplayName


class MainEventEnglishText(StrictEventDefinition):
    title: CityCatalogDisplayName
    dialogue: MainEventDialogue


class MainEventDefinition(StrictEventDefinition):
    eventId: CityCatalogIdentifier
    version: Annotated[int,Field(ge=1)]
    type: Literal['main']
    title: CityCatalogDisplayName
    storylineId: CityCatalogIdentifier
    sequence: Annotated[int,Field(ge=1)]
    previousEventId: CityCatalogIdentifier | None
    giverNpcId: CityCatalogIdentifier
    receiverNpcId: CityCatalogIdentifier
    objective: MainEventObjective
    reward: MainEventReward
    dialogue: MainEventDialogue
    english: MainEventEnglishText | None = Field(default=None,exclude=True)

    @model_validator(mode='after')
    def validate_main_event_participants(self):
        if self.giverNpcId not in NPC_DEFINITION_CATALOG.npcs or self.receiverNpcId not in NPC_DEFINITION_CATALOG.npcs:
            raise ValueError('메인 의뢰의 수령·전달 NPC가 등록되지 않았습니다.')
        if (self.sequence == 1) != (self.previousEventId is None):
            raise ValueError('첫 의뢰만 선행 의뢰가 없어야 합니다.')
        return self


class MainEventCatalog(StrictEventDefinition):
    version: Annotated[int,Field(ge=1,le=1)]
    events: Annotated[dict[CityCatalogIdentifier,MainEventDefinition],Field(min_length=1)]

    @model_validator(mode='after')
    def validate_main_story_sequences(self):
        current_story_groups = {}
        for current_event_identifier,current_event_definition in self.events.items():
            if current_event_definition.english is None:
                raise ValueError('현재 메인 의뢰의 영문 제목·대사가 누락되었습니다.')
            if current_event_identifier != current_event_definition.eventId:
                raise ValueError('메인 의뢰 카탈로그 키와 eventId가 다릅니다.')
            current_story_groups.setdefault(current_event_definition.storylineId,[]).append(current_event_definition)
        for current_story_events in current_story_groups.values():
            ordered_story_events = sorted(current_story_events,key=lambda current_event_definition:current_event_definition.sequence)
            previous_event_identifier = None
            for expected_sequence_number,current_event_definition in enumerate(ordered_story_events,1):
                if current_event_definition.sequence != expected_sequence_number or current_event_definition.previousEventId != previous_event_identifier:
                    raise ValueError('메인 의뢰는 같은 이야기에서 누락·중복·분기 없이 직전 순서를 참조해야 합니다.')
                previous_event_identifier = current_event_definition.eventId
        return self


def load_main_events(current_catalog_path=MAIN_EVENT_CATALOG_PATH):
    return MainEventCatalog.model_validate(read_catalog(current_catalog_path))


MAIN_EVENT_DEFINITION_CATALOG = load_main_events()


def localize_main_event_text(current_event_identifier,current_original_text,current_text_language,current_text_field):
    """같은 항목의 수령 원문과 일치하는 번역만 적용한다."""
    if current_text_language not in (event_actions.KOREAN, event_actions.ENGLISH):
        raise ValueError('의뢰 표시 언어는 한국어·영어만 지원합니다.')
    if current_text_field not in (EVENT_TITLE,'offer','progress','complete'):
        raise ValueError('의뢰 번역 항목은 제목·수령·진행·완료만 지원합니다.')
    if current_text_language == event_actions.KOREAN:
        return current_original_text
    current_event_definition = MAIN_EVENT_DEFINITION_CATALOG.events.get(current_event_identifier)
    if current_event_definition is None:
        return current_original_text  # 카탈로그에서 제거된 과거 수령 기록의 원문 보존
    if current_text_field == EVENT_TITLE:
        current_source_text = current_event_definition.title
        current_translated_text = current_event_definition.english.title
    else:
        current_source_text = getattr(current_event_definition.dialogue,current_text_field)
        current_translated_text = getattr(current_event_definition.english.dialogue,current_text_field)
    return current_translated_text if current_original_text == current_source_text else current_original_text
