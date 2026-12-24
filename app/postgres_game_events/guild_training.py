"""해부 입문 수업의 서버 내부 전이. 호출자는 인증·현지 NPC 접근과 잠금·저장을 책임진다."""
from copy import deepcopy
from .quest_limits import require_quest_capacity
from pathlib import Path
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.postgres_game_achievements import CATALOG as ACHIEVEMENT_DEFINITION_CATALOG, record_event
from .content import read_catalog
from .content import resolve_city_facility
from .content import resolve_npc_facility
from .main_event_catalog import MAIN_EVENT_DEFINITION_CATALOG
from .facility_access import require_facility_citizenship, CITIZENSHIP_TIME_ADAPTER
from .content import MATERIAL_DEFINITION_CATALOG
from .content import SKILL_CARD_CATALOG, read_stored_skill_cards, store_player_skill_card

GUILD_TRAINING_CARD_IDENTIFIER = 'monster-dissection-card'
GUILD_TRAINING_CONFIG_PATH = Path(__file__).resolve().parents[2] / 'ledger/events/guild-dissection-practice.yaml'


class GuildTrainingDefinition(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', frozen=True)
    version: Annotated[int, Field(ge=1)]
    eventId: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*$")]
    achievementId: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*$")]
    npcId: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*$")]
    facilityId: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*$")]
    materialId: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*$")]
    quantity: Annotated[int, Field(ge=1)]
    moneyP: Annotated[int, Field(ge=0)]

    @model_validator(mode='after')
    def validate_training_content_references(self):
        if resolve_city_facility(self.facilityId).kind != 'guild':
            raise ValueError('입문 수업은 등록된 길드 시설이어야 합니다.')
        resolve_npc_facility(self.npcId,self.facilityId)
        if self.materialId not in MATERIAL_DEFINITION_CATALOG.materials:
            raise ValueError('수업 전달 재료가 등록되지 않았습니다.')
        current_achievement_definition = ACHIEVEMENT_DEFINITION_CATALOG.achievements.get(self.achievementId)
        if (current_achievement_definition is None or current_achievement_definition.scope != 'GENERAL'
                or current_achievement_definition.cp != 0 or current_achievement_definition.sp != 0
                or current_achievement_definition.skills != []
                or not current_achievement_definition.completionRecordOnly
                or len(current_achievement_definition.checklist) != 1):
            raise ValueError('입문 수업은 포인트·직접 스킬 지급 없는 일반 완료 업적에 연결해야 합니다.')
        current_completion_criterion = next(iter(current_achievement_definition.checklist.values()))
        if current_completion_criterion.event != 'event_completed' or current_completion_criterion.eventId != self.eventId:
            raise ValueError('수업과 업적 완료 이벤트가 일치하지 않습니다.')
        current_reward_definition = SKILL_CARD_CATALOG.cards[GUILD_TRAINING_CARD_IDENTIFIER]
        if current_reward_definition.grantsSkill != 'monster_dissection' or current_reward_definition.literacyRequired != 1:
            raise ValueError('해부 수업 보상 카드는 몬스터 해부·문해 1 조건이어야 합니다.')
        return self


class GuildTrainingProgress(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', frozen=True)
    eventId: str
    definitionSnapshot: GuildTrainingDefinition
    acceptedAt: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    completedAt: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    consumedMaterials: dict[str, Annotated[int, Field(ge=1)]] = Field(default_factory=dict)
    coinsGranted: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode='after')
    def validate_training_progress_order(self):
        if self.eventId != self.definitionSnapshot.eventId:
            raise ValueError('수업 진행과 수령 당시 정의 ID가 다릅니다.')
        if self.completedAt is None and (self.consumedMaterials or self.coinsGranted):
            raise ValueError('미완료 수업에는 정산 기록이 있을 수 없습니다.')
        if self.completedAt is not None and self.completedAt < self.acceptedAt:
            raise ValueError('수업 완료 시각이 수령보다 빠릅니다.')
        if self.completedAt is not None:
            expected_consumed_materials = {self.definitionSnapshot.materialId:self.definitionSnapshot.quantity}
            if self.consumedMaterials != expected_consumed_materials or self.coinsGranted != self.definitionSnapshot.moneyP:
                raise ValueError('수업 완료 원장은 수령 당시 재료·보상 조건과 일치해야 합니다.')
        return self


class GuildTrainingEventLink(BaseModel):
    model_config = ConfigDict(strict=True,extra='forbid',frozen=True)
    version: Annotated[int,Field(ge=1,le=1)]
    eventId: Annotated[str,Field(pattern=r"^[a-z][a-z0-9-]*$")]
    achievementId: Annotated[str,Field(pattern=r"^[a-z][a-z0-9-]*$")]


def load_guild_training_definition():
    current_training_link = GuildTrainingEventLink.model_validate(read_catalog(GUILD_TRAINING_CONFIG_PATH))
    current_main_event = MAIN_EVENT_DEFINITION_CATALOG.events.get(current_training_link.eventId)
    if current_main_event is None:
        raise ValueError('수업의 메인 의뢰 정의가 없습니다.')
    if current_main_event.giverNpcId != current_main_event.receiverNpcId or len(current_main_event.objective.items) != 1:
        raise ValueError('입문 수업은 같은 NPC에게 한 종류 재료를 전달해야 합니다.')
    from .content import NPC_DEFINITION_CATALOG
    current_training_npc = NPC_DEFINITION_CATALOG.npcs[current_main_event.giverNpcId]
    current_material_requirement = current_main_event.objective.items[0]
    return GuildTrainingDefinition(version=current_main_event.version,eventId=current_main_event.eventId,
        achievementId=current_training_link.achievementId,npcId=current_main_event.giverNpcId,
        facilityId=current_training_npc.facilityId,materialId=current_material_requirement.itemId,
        quantity=current_material_requirement.quantity,moneyP=current_main_event.reward.moneyP)


GUILD_TRAINING_DEFINITION = load_guild_training_definition()


def process_guild_training(current_player_data, current_player_identifier, current_facility_identifier,
        current_npc_identifier, confirmed_citizenship_records, current_server_timestamp, *, complete_training_requested=False):
    """한 잠금·트랜잭션 내 호출 후 저장한다. 검증 실패 시 입력 플레이어를 변경하지 않는다."""
    if type(complete_training_requested) is not bool:
        raise ValueError('수업 완료 요청은 참/거짓이어야 합니다.')
    current_training_definition = GUILD_TRAINING_DEFINITION
    current_validated_timestamp = CITIZENSHIP_TIME_ADAPTER.validate_python(current_server_timestamp)
    current_training_progress = None
    if 'guildTraining' in current_player_data:
        current_training_progress = GuildTrainingProgress.model_validate(current_player_data['guildTraining'])
        if current_training_progress.eventId != current_training_definition.eventId:
            raise ValueError('등록되지 않은 수업 진행 기록입니다.')
        current_training_definition = current_training_progress.definitionSnapshot
    if (current_facility_identifier != current_training_definition.facilityId
            or current_npc_identifier != current_training_definition.npcId):
        raise ValueError('수업을 수령한 길드의 하린에게 방문해야 합니다.')
    if current_training_progress is not None and current_training_progress.completedAt is not None:
        return current_training_progress.model_dump()
    require_facility_citizenship(current_player_identifier,current_facility_identifier,
        'complete_main_quest' if complete_training_requested else 'accept_quest',
        confirmed_citizenship_records,current_validated_timestamp)
    if not complete_training_requested and current_training_progress is not None:
        return current_training_progress.model_dump()
    if not complete_training_requested:
        require_quest_capacity(current_player_data,current_player_identifier,current_server_timestamp=current_validated_timestamp)
    updated_player_record = deepcopy(current_player_data)
    if not complete_training_requested:
        current_training_progress = GuildTrainingProgress(eventId=current_training_definition.eventId,
            definitionSnapshot=current_training_definition,acceptedAt=current_validated_timestamp)
    else:
        if current_training_progress is None:
            raise ValueError('수업을 먼저 수령해야 합니다.')
        current_material_inventory = updated_player_record.get('materials',{})
        if not isinstance(current_material_inventory,dict):
            raise ValueError('전달 재료 가방 형식이 올바르지 않습니다.')
        current_material_quantity = current_material_inventory.get(current_training_definition.materialId,0)
        if type(current_material_quantity) is not int or current_material_quantity < current_training_definition.quantity:
            raise ValueError('수업에 전달할 재료가 부족합니다.')
        current_player_coins = updated_player_record['coins']
        if type(current_player_coins) is not int or current_player_coins < 0:
            raise ValueError('화폐 잔고가 올바르지 않습니다.')
        current_remaining_quantity = current_material_quantity-current_training_definition.quantity
        if current_remaining_quantity:
            current_material_inventory[current_training_definition.materialId] = current_remaining_quantity
        else:
            del current_material_inventory[current_training_definition.materialId]
        updated_player_record['coins'] += current_training_definition.moneyP
        current_training_progress = GuildTrainingProgress(eventId=current_training_definition.eventId,
            definitionSnapshot=current_training_definition,acceptedAt=current_training_progress.acceptedAt,completedAt=current_validated_timestamp,
            consumedMaterials={current_training_definition.materialId:current_training_definition.quantity},
            coinsGranted=current_training_definition.moneyP)
        current_reward_definition = SKILL_CARD_CATALOG.cards[GUILD_TRAINING_CARD_IDENTIFIER]
        if (current_reward_definition.grantsSkill not in updated_player_record['skills']
                and GUILD_TRAINING_CARD_IDENTIFIER not in read_stored_skill_cards(updated_player_record)):
            store_player_skill_card(updated_player_record,GUILD_TRAINING_CARD_IDENTIFIER,
                'event',current_training_definition.eventId,current_validated_timestamp)
        record_event(updated_player_record,'event_completed',current_training_definition.eventId,current_validated_timestamp)
    updated_player_record['guildTraining'] = current_training_progress.model_dump()
    updated_player_record['version'] += 1
    current_player_data.clear()
    current_player_data.update(updated_player_record)
    return current_training_progress.model_dump()
