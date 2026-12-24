"""교역 메인 의뢰의 플레이어별 일회 수령·완료 전이. 저장·인증은 호출자 책임이다."""
from copy import deepcopy
from .quest_limits import require_quest_capacity
from typing import Annotated
from uuid import uuid4
from pydantic import Field, TypeAdapter, model_validator
from .main_event_catalog import StrictEventDefinition, MainEventDefinition, MAIN_EVENT_DEFINITION_CATALOG
from .content import CityCatalogIdentifier
from .content import NPC_DEFINITION_CATALOG
from .facility_access import CITIZENSHIP_TIME_ADAPTER, require_facility_citizenship
from app.postgres_game_achievements import record_event

TRADE_MAIN_STORY_ID = 'three-town-trade-route'


class MainEventProgress(StrictEventDefinition):
    instanceId: Annotated[str,Field(pattern=r'^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$')]
    playerId: Annotated[str,Field(min_length=1,pattern=r'\S')]
    definitionSnapshot: MainEventDefinition
    acceptedAt: Annotated[float,Field(ge=0,allow_inf_nan=False)]
    completedAt: Annotated[float,Field(ge=0,allow_inf_nan=False)] | None = None
    consumedMaterials: dict[CityCatalogIdentifier,Annotated[int,Field(ge=1)]] = Field(default_factory=dict)
    coinsGranted: Annotated[int,Field(ge=0)] = 0

    @model_validator(mode='after')
    def validate_main_event_receipt(self):
        if self.definitionSnapshot.storylineId != TRADE_MAIN_STORY_ID:
            raise ValueError('지원하는 교역 메인 진행이 아닙니다.')
        if self.completedAt is None:
            if self.consumedMaterials or self.coinsGranted:
                raise ValueError('미완료 의뢰에 정산 내역이 있습니다.')
        else:
            expected_material_costs = {current_required_material.itemId:current_required_material.quantity
                                       for current_required_material in self.definitionSnapshot.objective.items}
            if (self.completedAt < self.acceptedAt or self.consumedMaterials != expected_material_costs
                    or self.coinsGranted != self.definitionSnapshot.reward.moneyP):
                raise ValueError('완료 원장이 수령 조건 또는 시간 순서와 다릅니다.')
        return self


MAIN_PROGRESS_RECORD_ADAPTER = TypeAdapter(dict[CityCatalogIdentifier,MainEventProgress])


def process_main_event(current_player_data,current_player_identifier,current_event_identifier,
        current_npc_identifier,confirmed_citizenship_records,current_server_timestamp,*,complete_event_requested=False):
    if type(complete_event_requested) is not bool:
        raise ValueError('완료 요청은 참/거짓이어야 합니다.')
    if not isinstance(current_player_identifier,str) or not current_player_identifier.strip():
        raise ValueError('의뢰 주체 플레이어가 올바르지 않습니다.')
    current_validated_timestamp = CITIZENSHIP_TIME_ADAPTER.validate_python(current_server_timestamp)
    current_progress_records = MAIN_PROGRESS_RECORD_ADAPTER.validate_python(current_player_data.get('mainEvents',{}),strict=True)
    for stored_event_identifier,stored_progress_record in current_progress_records.items():
        if stored_event_identifier != stored_progress_record.definitionSnapshot.eventId or stored_progress_record.playerId != current_player_identifier:
            raise ValueError('의뢰 진행의 주체 또는 이벤트 ID가 일치하지 않습니다.')
    current_event_progress = current_progress_records.get(current_event_identifier)
    current_event_definition = current_event_progress.definitionSnapshot if current_event_progress else MAIN_EVENT_DEFINITION_CATALOG.events.get(current_event_identifier)
    if current_event_definition is None or current_event_definition.storylineId != TRADE_MAIN_STORY_ID:
        raise ValueError('등록된 교역 메인 의뢰가 아닙니다.')
    expected_npc_identifier = current_event_definition.receiverNpcId if complete_event_requested else current_event_definition.giverNpcId
    if current_npc_identifier != expected_npc_identifier:
        raise ValueError('지정된 수령 또는 전달 NPC를 방문해야 합니다.')
    if current_event_progress and current_event_progress.completedAt is not None:
        return current_event_progress.model_dump()
    current_npc_definition = NPC_DEFINITION_CATALOG.npcs[current_npc_identifier]
    require_facility_citizenship(current_player_identifier,current_npc_definition.facilityId,
        'complete_main_quest' if complete_event_requested else 'accept_quest',confirmed_citizenship_records,current_validated_timestamp)
    if current_event_definition.previousEventId:
        previous_event_progress = current_progress_records.get(current_event_definition.previousEventId)
        if (previous_event_progress is None or previous_event_progress.completedAt is None
                or previous_event_progress.completedAt > current_validated_timestamp):
            raise ValueError('선행 메인 의뢰를 먼저 완료해야 합니다.')
    if current_event_progress and not complete_event_requested:
        return current_event_progress.model_dump()
    if not complete_event_requested:
        require_quest_capacity(current_player_data,current_player_identifier,current_server_timestamp=current_validated_timestamp)
    updated_player_record = deepcopy(current_player_data)
    if not complete_event_requested:
        current_event_progress = MainEventProgress(instanceId=str(uuid4()),playerId=current_player_identifier,
            definitionSnapshot=current_event_definition,acceptedAt=current_validated_timestamp)
    else:
        if current_event_progress is None:
            raise ValueError('메인 의뢰를 먼저 수령해야 합니다.')
        current_material_inventory = updated_player_record.get('materials',{})
        if not isinstance(current_material_inventory,dict):
            raise ValueError('전달 재료 가방 형식이 올바르지 않습니다.')
        consumed_material_quantities = {}
        for current_required_material in current_event_definition.objective.items:
            current_material_quantity = current_material_inventory.get(current_required_material.itemId,0)
            if type(current_material_quantity) is not int or current_material_quantity < current_required_material.quantity:
                raise ValueError('전달할 재료가 부족하거나 수량이 잘못되었습니다.')
            consumed_material_quantities[current_required_material.itemId] = current_required_material.quantity
        if type(updated_player_record['coins']) is not int or updated_player_record['coins'] < 0:
            raise ValueError('화폐 잔고가 올바르지 않습니다.')
        for current_material_identifier,current_consumed_quantity in consumed_material_quantities.items():
            current_remaining_quantity = current_material_inventory[current_material_identifier]-current_consumed_quantity
            if current_remaining_quantity:
                current_material_inventory[current_material_identifier] = current_remaining_quantity
            else:
                del current_material_inventory[current_material_identifier]
        updated_player_record['coins'] += current_event_definition.reward.moneyP
        current_event_progress = MainEventProgress(**(current_event_progress.model_dump() | dict(
            completedAt=current_validated_timestamp,consumedMaterials=consumed_material_quantities,coinsGranted=current_event_definition.reward.moneyP)))
        record_event(updated_player_record,'event_completed',current_event_identifier,current_validated_timestamp)
    updated_player_record.setdefault('mainEvents',{})[current_event_identifier] = current_event_progress.model_dump()
    updated_player_record['version'] += 1
    current_player_data.clear()
    current_player_data.update(updated_player_record)
    return current_event_progress.model_dump()
