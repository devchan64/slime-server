"""기간 의뢰의 수령·납품 전이. 호출자가 인증·잠금·시설 접근·저장을 담당한다."""
from app.domain import world_season
from . import event_actions
from app.domain.player import advance_version
from app.domain.rewards import COINS, apply_currency_reward
from copy import deepcopy
from .event_actions import (
    ACCEPT_EVENT, COMPLETE_EVENT, EVENT_EXPIRED, required_event_npc,
)
from .facility_access import CITIZENSHIP_TIME_ADAPTER, require_facility_citizenship
from .content import NPC_DEFINITION_CATALOG
from .quest_limits import require_quest_capacity
from .timed_event_records import (read_timed_event_records, TimedEventProgress,
    project_timed_event_status, TIMED_EVENT_DELIVERY_SECONDS)


def process_timed_event_action(current_player_data, current_player_identifier, current_offer_identifier,
        current_npc_identifier, current_action_name, current_server_timestamp):
    current_validated_timestamp = CITIZENSHIP_TIME_ADAPTER.validate_python(current_server_timestamp)
    if current_action_name not in (ACCEPT_EVENT, COMPLETE_EVENT):
        raise ValueError('지원하는 기간 의뢰 명령이 아닙니다.')
    current_offer_records, current_progress_records = read_timed_event_records(current_player_data, current_player_identifier)
    current_offer_record = current_offer_records.get(current_offer_identifier)
    if current_offer_record is None:
        raise ValueError('먼저 NPC에게 해당 의뢰의 노출·조건을 확인하세요.')
    current_progress_record = current_progress_records.get(current_offer_identifier)
    current_event_definition = current_offer_record.definitionSnapshot
    current_expected_npc = required_event_npc(current_event_definition, current_action_name)
    if current_npc_identifier != current_expected_npc:
        raise ValueError('지정된 수령·전달 NPC가 아닙니다.')
    if current_progress_record and (current_action_name == ACCEPT_EVENT or current_progress_record.completedAt is not None):
        return current_progress_record.model_dump()
    random_offer = current_action_name == ACCEPT_EVENT and current_event_definition.type == event_actions.RANDOM_EVENT
    if not world_season.allows(current_player_data, current_validated_timestamp, random_offer=random_offer):
        raise ValueError("월드 시즌의 의뢰 접수 기한이 지났습니다.")
    if current_action_name == COMPLETE_EVENT and current_progress_record is None:
        raise ValueError('먼저 의뢰를 수령하세요.')
    if current_action_name == ACCEPT_EVENT:
        if not current_offer_record.startsAt <= current_validated_timestamp < current_offer_record.endsAt:
            raise ValueError('의뢰 수령 기한이 지났습니다.')
        require_quest_capacity(current_player_data, current_player_identifier, current_server_timestamp=current_validated_timestamp)
    elif project_timed_event_status(current_progress_record, current_validated_timestamp) == EVENT_EXPIRED:
        raise ValueError('의뢰 전달 기한이 지났습니다.')
    require_facility_citizenship(current_player_identifier, NPC_DEFINITION_CATALOG.npcs[current_npc_identifier].facilityId,
        'accept_quest', current_player_data.get('citizenships', []), current_validated_timestamp)
    current_updated_player = deepcopy(current_player_data)
    if current_action_name == ACCEPT_EVENT:
        current_deadline_base = current_validated_timestamp if current_event_definition.type == event_actions.RANDOM_EVENT else current_offer_record.endsAt
        current_progress_record = TimedEventProgress(offerSnapshot=current_offer_record, acceptedAt=current_validated_timestamp,
            deliveryDeadline=current_deadline_base + TIMED_EVENT_DELIVERY_SECONDS)
    else:
        current_required_materials = {current_item_entry.itemId: current_item_entry.quantity for current_item_entry in current_event_definition.objective.items}
        current_material_inventory = current_updated_player.get('materials', {})
        if type(current_material_inventory) is not dict or type(current_updated_player['coins']) is not int or current_updated_player['coins'] < 0:
            raise ValueError('의뢰 정산 재산 형식이 올바르지 않습니다.')
        for current_material_identifier, current_required_quantity in current_required_materials.items():
            current_owned_quantity = current_material_inventory.get(current_material_identifier, 0)
            if type(current_owned_quantity) is not int or current_owned_quantity < current_required_quantity:
                raise ValueError('전달할 재료가 부족합니다.')
            current_remaining_quantity = current_owned_quantity - current_required_quantity
            if current_remaining_quantity:
                current_material_inventory[current_material_identifier] = current_remaining_quantity
            else:
                del current_material_inventory[current_material_identifier]
        current_updated_player[COINS] = apply_currency_reward(current_updated_player[COINS], current_event_definition.reward.moneyP)
        current_progress_record = TimedEventProgress.model_validate(current_progress_record.model_dump() | dict(
            completedAt=current_validated_timestamp, consumedMaterials=current_required_materials, coinsGranted=current_event_definition.reward.moneyP))
    current_updated_player.setdefault('timedEvents', {})[current_offer_identifier] = current_progress_record.model_dump()
    advance_version(current_updated_player)
    current_player_data.update(current_updated_player)
    return current_progress_record.model_dump()
