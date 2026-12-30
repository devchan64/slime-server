"""현지 NPC의 의뢰 조건·대사 조회. 조회는 수령이나 보상 지급을 실행하지 않는다."""
import time
from app.domain import raw_stock
from app.rule_errors import require
from .event_actions import (
    ACCEPT_EVENT, COMPLETE_EVENT, EVENT_AVAILABLE, EVENT_LOCKED, EVENT_ACCEPTED, EVENT_COMPLETED,
    GIVER_REQUIRED, RECEIVER_REQUIRED,
)
from .facility_access import CITIZENSHIP_RECORD_ADAPTER
from .main_event_catalog import MAIN_EVENT_DEFINITION_CATALOG, localize_main_event_text
from .main_event_progress import MAIN_PROGRESS_RECORD_ADAPTER
from .main_event_views import project_event_journal
from .content import NPC_DEFINITION_CATALOG
from .content import MATERIAL_DEFINITION_CATALOG
from .quest_limits import count_accepted_quests, QUEST_ACCEPTANCE_POLICY


def project_npc_main_events(current_player_data,current_player_identifier,current_npc_identifier,current_server_timestamp):
    current_npc_definition = NPC_DEFINITION_CATALOG.npcs[current_npc_identifier]
    current_journal_entries = {current_journal_entry['eventId']:current_journal_entry
        for current_journal_entry in project_event_journal(current_player_data,current_player_identifier)}
    current_trade_records = MAIN_PROGRESS_RECORD_ADAPTER.validate_python(current_player_data.get('mainEvents',{}),strict=True)
    current_citizenship_records = CITIZENSHIP_RECORD_ADAPTER.validate_python(current_player_data.get('citizenships',[]),strict=True)
    current_citizenship_valid = any(current_citizenship_record.playerId==current_player_identifier
        and current_citizenship_record.cityId==current_npc_definition.cityId
        and current_citizenship_record.startsAt<=current_server_timestamp<current_citizenship_record.expiresAt
        for current_citizenship_record in current_citizenship_records)
    current_accepted_count = count_accepted_quests(current_player_data,current_player_identifier,current_server_timestamp=current_server_timestamp)
    current_event_entries = []
    for current_event_identifier in dict.fromkeys([*MAIN_EVENT_DEFINITION_CATALOG.events,*current_trade_records]):
        current_catalog_definition = MAIN_EVENT_DEFINITION_CATALOG.events.get(current_event_identifier)
        current_event_definition = current_trade_records[current_event_identifier].definitionSnapshot if current_event_identifier in current_trade_records else current_catalog_definition
        current_journal_entry = current_journal_entries.get(current_event_identifier)
        current_giver_identifier = current_journal_entry['giver']['id'] if current_journal_entry else current_event_definition.giverNpcId
        current_receiver_identifier = current_journal_entry['receiver']['id'] if current_journal_entry else current_event_definition.receiverNpcId
        if current_npc_identifier not in (current_giver_identifier,current_receiver_identifier):
            continue
        current_block_reasons = []
        current_action_name = None
        if current_journal_entry is None:
            current_event_status = EVENT_AVAILABLE
            current_dialogue_text = current_event_definition.dialogue.offer
            if current_npc_identifier != current_event_definition.giverNpcId:
                current_block_reasons.append(GIVER_REQUIRED)
            if current_event_definition.previousEventId and current_journal_entries.get(current_event_definition.previousEventId,{}).get('status')!=EVENT_COMPLETED:
                current_block_reasons.append('PREREQUISITE_REQUIRED')
            if current_accepted_count>=QUEST_ACCEPTANCE_POLICY.maximumAcceptedCount:
                current_block_reasons.append('QUEST_LIMIT_REACHED')
            current_action_name = ACCEPT_EVENT
            current_item_entries = []
            for current_item_requirement in current_event_definition.objective.items:
                current_material_definition = MATERIAL_DEFINITION_CATALOG.materials[current_item_requirement.itemId]
                current_owned_quantity = raw_stock.available(current_player_data, current_item_requirement.itemId)
                if type(current_owned_quantity) is not int or current_owned_quantity<0:
                    raise ValueError('의뢰 재료의 현재 수량이 올바르지 않습니다.')
                current_item_entries.append(dict(itemId=current_item_requirement.itemId,required=current_item_requirement.quantity,
                    owned=current_owned_quantity,nameTranslations=dict(ko=current_material_definition.name,en=current_material_definition.englishName)))
            current_money_reward = current_event_definition.reward.moneyP
        else:
            current_event_status = current_journal_entry['status']
            current_dialogue_text = current_event_definition.dialogue.complete if current_event_status==EVENT_COMPLETED else current_event_definition.dialogue.progress
            current_item_entries = current_journal_entry['items']
            current_money_reward = current_journal_entry['moneyP']
            if current_event_status==EVENT_ACCEPTED:
                current_action_name = COMPLETE_EVENT
                if current_npc_identifier != current_journal_entry['receiver']['id']:
                    current_block_reasons.append(RECEIVER_REQUIRED)
                if not current_journal_entry['materialsSufficient']:
                    current_block_reasons.append('MATERIALS_REQUIRED')
        if current_action_name is not None and not current_citizenship_valid:
            current_block_reasons.append('CITIZENSHIP_REQUIRED')
        if current_event_status==EVENT_AVAILABLE and current_block_reasons:
            current_event_status=EVENT_LOCKED
        current_event_entries.append(dict(eventId=current_event_identifier,title=current_event_definition.title,
            status=current_event_status,dialogue=current_dialogue_text,items=current_item_entries,moneyP=current_money_reward,
            action=current_action_name,canExecute=current_action_name is not None and not current_block_reasons,
            blockedReasons=current_block_reasons,giverNpcId=current_giver_identifier,
            receiverNpcId=current_receiver_identifier))
    return dict(npc=dict(id=current_npc_identifier,name=current_npc_definition.name,cityId=current_npc_definition.cityId,
        facilityId=current_npc_definition.facilityId),entries=current_event_entries,
        acceptedCount=current_accepted_count,maximumAcceptedCount=QUEST_ACCEPTANCE_POLICY.maximumAcceptedCount)
