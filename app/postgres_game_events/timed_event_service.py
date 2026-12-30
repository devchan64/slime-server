"""플레이어 잠금 안의 기간 의뢰 노출·조회·명령과 상태 저장."""
from app.domain import raw_stock
from app.domain import world_season
from . import event_actions
from psycopg.types.json import Jsonb
from app.rule_errors import require, RuleError
from .event_actions import (
    ACCEPT_EVENT, COMPLETE_EVENT, EVENT_AVAILABLE, EVENT_LOCKED, EVENT_COMPLETED,
    GIVER_REQUIRED, RECEIVER_REQUIRED,
    required_event_npc, timed_event_action,
)
from .facility_access import require_facility_citizenship
from .content import MATERIAL_DEFINITION_CATALOG
from .content import NPC_DEFINITION_CATALOG
from .quest_limits import count_accepted_quests, QUEST_ACCEPTANCE_POLICY
from .timed_event_availability import (store_random_event_occurrence, list_scheduled_event_windows,
    RANDOM_EVENT_CONTENT_ID, TIMED_EVENT_POLICY)
from .timed_event_records import (TimedEventOffer, TIMED_EVENT_DEFINITION_CATALOG, read_timed_event_records,
    project_timed_event_status, TIMED_EVENT_DELIVERY_SECONDS)
from .timed_event_progress import process_timed_event_action

TIMED_EVENT_PAGE_SIZE = 50


def read_timed_event_timestamp(current_database_connection):
    return current_database_connection.execute(
        'SELECT extract(epoch FROM statement_timestamp())::double precision AS observed_at').fetchone()['observed_at']


def persist_current_timed_offers(current_database_connection, current_player_record, current_npc_identifier, current_server_timestamp):
    current_random_definition = TIMED_EVENT_DEFINITION_CATALOG.events[RANDOM_EVENT_CONTENT_ID]
    current_available_windows = list_scheduled_event_windows(current_server_timestamp)
    if (current_npc_identifier in (current_random_definition.giverNpcId, current_random_definition.receiverNpcId)
            and world_season.allows(current_player_record["data"], current_server_timestamp, random_offer=True)):
        current_random_record = store_random_event_occurrence(current_database_connection, current_player_record['id'])
        current_player_record['data'] = current_database_connection.execute(
            'SELECT data FROM game.players WHERE id=%s', (current_player_record['id'],)).fetchone()['data']
        if current_random_record and current_random_record['eventId'] is not None:
            current_available_windows.append(dict(periodId=current_random_record['periodDate'], eventId=current_random_record['eventId'],
                startsAt=current_random_record['generatedAt'], endsAt=current_random_record['periodEndsAt']))
    current_offer_records, _ = read_timed_event_records(current_player_record['data'], current_player_record['id'])
    current_offers_changed = False
    for current_available_window in current_available_windows:
        current_event_definition = TIMED_EVENT_DEFINITION_CATALOG.events[current_available_window['eventId']]
        if current_npc_identifier not in (current_event_definition.giverNpcId, current_event_definition.receiverNpcId):
            continue
        current_period_identifier = current_available_window.get('periodId', current_available_window.get('seasonId'))
        current_offer_identifier = f'{current_event_definition.type}:{current_period_identifier}:{current_event_definition.eventId}'
        if current_offer_identifier not in current_offer_records:
            current_offer_record = TimedEventOffer(offerId=current_offer_identifier, playerId=current_player_record['id'],
                periodId=current_period_identifier, policyVersion=TIMED_EVENT_POLICY.version, definitionSnapshot=current_event_definition,
                startsAt=current_available_window['startsAt'], endsAt=current_available_window['endsAt'])
            current_player_record['data'].setdefault('timedEventOffers', {})[current_offer_identifier] = current_offer_record.model_dump()
            current_offers_changed = True
    if current_offers_changed:
        current_database_connection.execute('UPDATE game.players SET data=%s WHERE id=%s',
            (Jsonb(current_player_record['data']), current_player_record['id']))


def project_timed_event_entry(fields, current_player_data, current_player_identifier, current_offer_record,
        current_progress_record, current_server_timestamp, current_npc_identifier, current_text_language):
    current_event_definition = current_offer_record.definitionSnapshot
    current_event_status = project_timed_event_status(current_progress_record, current_server_timestamp) if current_progress_record else EVENT_AVAILABLE
    current_action_name = timed_event_action(current_event_status, bool(current_progress_record))
    current_block_reasons = []
    current_item_entries = []
    for current_item_requirement in current_event_definition.objective.items:
        current_material_definition = MATERIAL_DEFINITION_CATALOG.materials[current_item_requirement.itemId]
        current_owned_quantity = raw_stock.available(current_player_data, current_item_requirement.itemId)
        if type(current_owned_quantity) is not int or current_owned_quantity < 0:
            raise ValueError('기간 의뢰 재료 보유량이 올바르지 않습니다.')
        current_item_entries.append(dict(itemId=current_item_requirement.itemId, required=current_item_requirement.quantity,
            owned=current_owned_quantity, nameTranslations=dict(ko=current_material_definition.name, en=current_material_definition.englishName)))
    if current_action_name:
        current_required_npc = required_event_npc(current_event_definition, current_action_name)
        if current_npc_identifier != current_required_npc:
            current_block_reasons.append(GIVER_REQUIRED if current_action_name == ACCEPT_EVENT else RECEIVER_REQUIRED)
        try:
            require_facility_citizenship(current_player_identifier, NPC_DEFINITION_CATALOG.npcs[current_required_npc].facilityId,
                'accept_quest', current_player_data.get('citizenships', []), current_server_timestamp)
        except ValueError:
            current_block_reasons.append('CITIZENSHIP_REQUIRED')
        if current_action_name == ACCEPT_EVENT and count_accepted_quests(current_player_data, current_player_identifier,
                current_server_timestamp=current_server_timestamp) >= QUEST_ACCEPTANCE_POLICY.maximumAcceptedCount:
            current_block_reasons.append('QUEST_LIMIT_REACHED')
        if current_action_name == COMPLETE_EVENT and any(current_item_entry['owned'] < current_item_entry['required'] for current_item_entry in current_item_entries):
            current_block_reasons.append('MATERIALS_REQUIRED')
    if current_event_status == EVENT_AVAILABLE and current_block_reasons:
        current_event_status = EVENT_LOCKED
    current_dialogue_stage = 'complete' if current_event_status == EVENT_COMPLETED else 'progress' if current_progress_record else 'offer'
    current_display_definition = current_event_definition if current_text_language == event_actions.KOREAN else current_event_definition.english
    current_receiver_definition = NPC_DEFINITION_CATALOG.npcs[current_event_definition.receiverNpcId]
    current_projected_deadline = (current_server_timestamp if current_event_definition.type == event_actions.RANDOM_EVENT else current_offer_record.endsAt) + TIMED_EVENT_DELIVERY_SECONDS
    return dict(offerId=current_offer_record.offerId, eventId=current_event_definition.eventId, type=current_event_definition.type,
        periodId=current_offer_record.periodId, title=current_display_definition.title,
        dialogue=getattr(current_display_definition.dialogue, current_dialogue_stage), status=current_event_status,
        action=current_action_name, canExecute=current_action_name is not None and not current_block_reasons, blockedReasons=current_block_reasons,
        items=current_item_entries, moneyP=current_event_definition.reward.moneyP, giverNpcId=current_event_definition.giverNpcId,
        receiverNpcId=current_event_definition.receiverNpcId,
        destination=dict(npcId=current_event_definition.receiverNpcId, name=current_receiver_definition.name,
            cityId=current_receiver_definition.cityId, facilityId=current_receiver_definition.facilityId,
            cityNameTranslations=fields[current_receiver_definition.cityId]["worldV2"]["nameTranslations"]),
        acceptanceEndsAt=current_offer_record.endsAt,
        deliveryDeadline=current_progress_record.deliveryDeadline if current_progress_record else current_projected_deadline,
        acceptedAt=current_progress_record.acceptedAt if current_progress_record else None,
        completedAt=current_progress_record.completedAt if current_progress_record else None)
