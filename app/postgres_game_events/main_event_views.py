"""본인 수령 의뢰의 읽기 전용 기록. 재료 충족과 완료 권한은 구분한다."""
from . import event_actions
import time
from app.domain import raw_stock
from app.rule_errors import require
from .main_event_progress import MAIN_PROGRESS_RECORD_ADAPTER
from .guild_training import GuildTrainingProgress
from .main_event_catalog import MAIN_EVENT_DEFINITION_CATALOG, localize_main_event_text
from .content import MATERIAL_DEFINITION_CATALOG
from .content import NPC_DEFINITION_CATALOG
from .quest_limits import count_accepted_quests, QUEST_ACCEPTANCE_POLICY


def project_event_journal(current_player_data,current_player_identifier):
    current_progress_records = MAIN_PROGRESS_RECORD_ADAPTER.validate_python(current_player_data.get('mainEvents',{}),strict=True)
    current_journal_entries = []
    current_material_inventory = current_player_data.get('materials',{})
    if not isinstance(current_material_inventory,dict):
        raise ValueError('의뢰 재료 가방이 올바르지 않습니다.')
    for current_event_identifier,current_event_progress in current_progress_records.items():
        current_event_definition = current_event_progress.definitionSnapshot
        if current_event_identifier != current_event_definition.eventId or current_event_progress.playerId != current_player_identifier:
            raise ValueError('의뢰 기록의 주체 또는 ID가 다릅니다.')
        current_journal_entries.append(dict(eventId=current_event_identifier,title=current_event_definition.title,
            giverNpcId=current_event_definition.giverNpcId,receiverNpcId=current_event_definition.receiverNpcId,
            acceptedAt=current_event_progress.acceptedAt,completedAt=current_event_progress.completedAt,
            moneyP=current_event_definition.reward.moneyP,
            items=[dict(itemId=current_item_requirement.itemId,required=current_item_requirement.quantity)
                   for current_item_requirement in current_event_definition.objective.items]))
    if 'guildTraining' in current_player_data:
        current_training_progress = GuildTrainingProgress.model_validate(current_player_data['guildTraining'])
        current_training_definition = current_training_progress.definitionSnapshot
        # 기존 수업 스냅샷에는 제목이 없어 등록된 의뢰의 현재 표시명만 읽는다.
        current_journal_entries.append(dict(eventId=current_training_definition.eventId,title=MAIN_EVENT_DEFINITION_CATALOG.events[current_training_definition.eventId].title,
            giverNpcId=current_training_definition.npcId,receiverNpcId=current_training_definition.npcId,
            acceptedAt=current_training_progress.acceptedAt,completedAt=current_training_progress.completedAt,
            moneyP=current_training_definition.moneyP,items=[dict(itemId=current_training_definition.materialId,required=current_training_definition.quantity)]))
    for current_journal_entry in current_journal_entries:
        for current_item_requirement in current_journal_entry['items']:
            current_owned_quantity = raw_stock.available(current_player_data, current_item_requirement['itemId'])
            if type(current_owned_quantity) is not int or current_owned_quantity < 0:
                raise ValueError('의뢰 재료의 현재 수량이 올바르지 않습니다.')
            current_item_requirement['owned'] = current_owned_quantity
            current_material_definition = MATERIAL_DEFINITION_CATALOG.materials[current_item_requirement['itemId']]
            current_item_requirement['nameTranslations'] = dict(ko=current_material_definition.name,en=current_material_definition.englishName)
        current_journal_entry['status'] = event_actions.EVENT_COMPLETED if current_journal_entry['completedAt'] is not None else event_actions.EVENT_ACCEPTED
        current_journal_entry['materialsSufficient'] = current_journal_entry['status']==event_actions.EVENT_ACCEPTED and all(
            current_item_requirement['owned']>=current_item_requirement['required'] for current_item_requirement in current_journal_entry['items'])
        for current_participant_role in ('giver','receiver'):
            current_npc_identifier = current_journal_entry.pop(current_participant_role+'NpcId')
            current_npc_definition = NPC_DEFINITION_CATALOG.npcs[current_npc_identifier]
            current_journal_entry[current_participant_role] = dict(id=current_npc_identifier,name=current_npc_definition.name,
                cityId=current_npc_definition.cityId,facilityId=current_npc_definition.facilityId)
    return sorted(current_journal_entries,key=lambda current_journal_entry:(current_journal_entry['acceptedAt'],current_journal_entry['eventId']))
