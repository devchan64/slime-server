"""공방 주문 재검증에 쓰는 입력과 요청 해시. 기존 선언 순서대로 직렬화한다."""

from hashlib import sha256
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Kind = Literal["craft", "consumable", "repair"]


Grade = Literal["low", "medium", "high"]


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedVersion: int = Field(ge=0, strict=True)


# 동일 이름 모델의 공개 OpenAPI 참조 경로를 유지한다.
ORDER_SCHEMA_MODULE = "app.postgres_game_items"


class Command(Version):
    __module__ = ORDER_SCHEMA_MODULE
    requestId: UUID


RAW_PROTECTION = "raw_material_protection"
RAW_PROTECTION_PATH = "/materials/protection"


class RawProtection(Command):
    materialId: str = Field(min_length=1, max_length=100)
    batchId: str = Field(min_length=1, max_length=100)
    batchVersion: int = Field(strict=True, ge=1)
    quantity: int = Field(strict=True, ge=1)
    protected: bool = Field(strict=True)


class Order(Command):
    quantity: int = Field(default=1, strict=True, ge=1, le=1000)
    quoteToken: str = Field(pattern=r"^[0-9a-f]{64}$")


class Refine(Order):
    collectionId: str = Field(min_length=1, max_length=100)
    grade: Grade


class Craft(Order):
    kind: Kind
    targetId: str = Field(min_length=1, max_length=100)
    expectedInstanceVersion: int | None = Field(default=None, strict=True, ge=1)


def command_digest(body, operation, rid, facility=None, card=None):
    prefix = (facility + ":" if facility else "") + (card + ":" if card else "")
    return sha256((prefix + operation + ":" + rid + ":" + body.model_dump_json()).encode()).hexdigest()


CityKind = Literal["craft", "repair", "material", "consumable"]


class MaterialInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    materialId: str = Field(min_length=1, max_length=100)
    quantity: int = Field(strict=True, ge=1, le=10000)


class BatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batchId: str = Field(min_length=1, max_length=200)
    quantity: int = Field(strict=True, ge=1, le=10000)


class CityOrder(Craft):
    kind: CityKind
    materialInputs: list[MaterialInput] | None = Field(default=None, min_length=1, max_length=50)
    batchInputs: list[BatchInput] | None = Field(default=None, min_length=1, max_length=50)


BUY_WORKSHOP_WATER = "buy_workshop_water"
MATERIAL_SALE = "material_sale"
CITIZENSHIP = "citizenship"
REVIEW_ACTION = "review_battle_action"
FIRST_LESSON = "first_literacy_lesson"
BUY_CARD = "buy_card"
USE_CARD = "use_card"
CLAIM_REFINED = "claim_refined"
LOADOUT = "loadout"
CONSUME = "consume"
CLAIM = "claim"
CITY_CLAIM = "city_claim"

STUDY = "study_knowledge"
PRACTICE = "practice_action"
