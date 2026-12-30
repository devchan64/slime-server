"""수동 전투와 자동전투가 공유하는 입력 계약. 직렬화 필드 순서를 보존한다."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.postgres_game_tactics import AutomaticBattlePattern

# 동명 요청 모델이 있어 FastAPI가 모듈 경로를 공개 스키마 참조에 포함한다.
COMMAND_SCHEMA_MODULE = "app.postgres_game_encounter"


class Command(BaseModel):
    __module__ = COMMAND_SCHEMA_MODULE
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    expectedVersion: int = Field(strict=True, ge=0)


class Ready(Command):
    reservationId: UUID


class Reserve(Command):
    monsterId: str = Field(min_length=1, max_length=80)


class Cell(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    column: int = Field(ge=0)
    row: int = Field(ge=0)


class Pattern(Command):
    pattern: AutomaticBattlePattern | None


class Loadout(Command):
    __module__ = COMMAND_SCHEMA_MODULE
    skillIds: list[str]
    actionIds: list[str] | None = None


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal[
        "ATTACK", "STANCE", "GUARD", "END_TURN", "MOVE", "SURRENDER", "SKILL", "AUTO_TURN", "AUTO_PLAY", "READY"
    ]
    enabled: bool | None = Field(default=None, strict=True)
    actionId: str | None = Field(default=None, max_length=80)
    endTurn: bool = Field(default=True, strict=True)
    battleId: UUID
    turnId: int = Field(strict=True, ge=1)
    targetId: str | None = Field(default=None, max_length=80)
    position: Cell | None = None


class Battle(Command):
    action: Action


class SkillLoadout(Command):
    skills: list[str]
    actionIds: list[str] | None = None
