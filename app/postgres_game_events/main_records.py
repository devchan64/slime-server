"""교역 의뢰의 저장 사본과 정산 내역을 검증한다."""

from typing import Annotated

from pydantic import Field, TypeAdapter, model_validator

from .content import CityCatalogIdentifier
from .main_event_catalog import MainEventDefinition, StrictEventDefinition

TRADE_MAIN_STORY_ID = "three-town-trade-route"


class MainEventProgress(StrictEventDefinition):
    instanceId: Annotated[str, Field(pattern=r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")]
    playerId: Annotated[str, Field(min_length=1, pattern=r"\S")]
    definitionSnapshot: MainEventDefinition
    acceptedAt: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    completedAt: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    consumedMaterials: dict[CityCatalogIdentifier, Annotated[int, Field(ge=1)]] = Field(default_factory=dict)
    coinsGranted: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode="after")
    def validate_main_event_receipt(self):
        if self.definitionSnapshot.storylineId != TRADE_MAIN_STORY_ID:
            raise ValueError("지원하는 교역 메인 진행이 아닙니다.")
        if self.completedAt is None:
            if self.consumedMaterials or self.coinsGranted:
                raise ValueError("미완료 의뢰에 정산 내역이 있습니다.")
        else:
            expected_material_costs = {
                current_required_material.itemId: current_required_material.quantity
                for current_required_material in self.definitionSnapshot.objective.items
            }
            if (
                self.completedAt < self.acceptedAt
                or self.consumedMaterials != expected_material_costs
                or self.coinsGranted != self.definitionSnapshot.reward.moneyP
            ):
                raise ValueError("완료 원장이 수령 조건 또는 시간 순서와 다릅니다.")
        return self


MAIN_PROGRESS_RECORD_ADAPTER = TypeAdapter(dict[CityCatalogIdentifier, MainEventProgress])
