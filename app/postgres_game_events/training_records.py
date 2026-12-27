"""입문 의뢰의 정의와 정산 내역을 검증한다."""

from app.domain import game_states
from app.domain import facility_codes
from app.domain import achievement_codes
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.postgres_game_achievements import CATALOG as ACHIEVEMENT_DEFINITION_CATALOG

from .content import (
    MATERIAL_DEFINITION_CATALOG,
    SKILL_CARD_CATALOG,
    resolve_city_facility,
    resolve_npc_facility,
)

GUILD_TRAINING_CARD_IDENTIFIER = "monster-dissection-card"


class GuildTrainingDefinition(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    version: Annotated[int, Field(ge=1)]
    eventId: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*$")]
    achievementId: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*$")]
    npcId: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*$")]
    facilityId: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*$")]
    materialId: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*$")]
    quantity: Annotated[int, Field(ge=1)]
    moneyP: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def validate_training_content_references(self):
        if resolve_city_facility(self.facilityId).kind != facility_codes.GUILD:
            raise ValueError("입문 수업은 등록된 길드 시설이어야 합니다.")
        resolve_npc_facility(self.npcId, self.facilityId)
        if self.materialId not in MATERIAL_DEFINITION_CATALOG.materials:
            raise ValueError("수업 전달 재료가 등록되지 않았습니다.")
        current_achievement_definition = ACHIEVEMENT_DEFINITION_CATALOG.achievements.get(self.achievementId)
        if (
            current_achievement_definition is None
            or current_achievement_definition.scope != achievement_codes.GENERAL
            or current_achievement_definition.cp != 0
            or current_achievement_definition.sp != 0
            or current_achievement_definition.skills != []
            or not current_achievement_definition.completionRecordOnly
            or len(current_achievement_definition.checklist) != 1
        ):
            raise ValueError("입문 수업은 포인트·직접 스킬 지급 없는 일반 완료 업적에 연결해야 합니다.")
        current_completion_criterion = next(iter(current_achievement_definition.checklist.values()))
        if (
            current_completion_criterion.event != achievement_codes.EVENT_COMPLETED
            or current_completion_criterion.eventId != self.eventId
        ):
            raise ValueError("수업과 업적 완료 이벤트가 일치하지 않습니다.")
        current_reward_definition = SKILL_CARD_CATALOG.cards[GUILD_TRAINING_CARD_IDENTIFIER]
        if (
            current_reward_definition.grantsSkill != game_states.MONSTER_DISSECTION
            or current_reward_definition.literacyRequired != 1
        ):
            raise ValueError("해부 수업 보상 카드는 몬스터 해부·문해 1 조건이어야 합니다.")
        return self


class GuildTrainingProgress(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    eventId: str
    definitionSnapshot: GuildTrainingDefinition
    acceptedAt: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    completedAt: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    consumedMaterials: dict[str, Annotated[int, Field(ge=1)]] = Field(default_factory=dict)
    coinsGranted: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode="after")
    def validate_training_progress_order(self):
        if self.eventId != self.definitionSnapshot.eventId:
            raise ValueError("수업 진행과 수령 당시 정의 ID가 다릅니다.")
        if self.completedAt is None and (self.consumedMaterials or self.coinsGranted):
            raise ValueError("미완료 수업에는 정산 기록이 있을 수 없습니다.")
        if self.completedAt is not None and self.completedAt < self.acceptedAt:
            raise ValueError("수업 완료 시각이 수령보다 빠릅니다.")
        if self.completedAt is not None:
            expected_consumed_materials = {
                self.definitionSnapshot.materialId: self.definitionSnapshot.quantity
            }
            if (
                self.consumedMaterials != expected_consumed_materials
                or self.coinsGranted != self.definitionSnapshot.moneyP
            ):
                raise ValueError("수업 완료 원장은 수령 당시 재료·보상 조건과 일치해야 합니다.")
        return self
