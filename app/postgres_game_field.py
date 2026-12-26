"""검증한 필드에서 한 칸 이동과 몬스터 배회를 처리한다."""

from app.application.field_move import (
    FIELD_MOVE as FIELD_MOVE,
    move_player as move_player,
)
from app.application.field_tick import (
    tick_field as tick_field,
)
from app.field_movement import (
    enumerate_bridge_cells as enumerate_bridge_cells,
    find_bridge_surface as find_bridge_surface,
    resolve_bridge_step as resolve_bridge_step,
    can_step as can_step,
    charge as charge,
    roam as roam,
)
from app.runtime_fields import (
    loaded_fields as loaded_fields,
    runtime_fields as runtime_fields,
)
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from app.postgres_game_players import access_token

router = APIRouter()


class Position(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    column: int = Field(ge=0)
    row: int = Field(ge=0)


class Move(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    expectedVersion: int = Field(ge=0, strict=True)
    position: Position


@router.post("/v1/game/moves")
def move(body: Move, request: Request, token=Depends(access_token)):
    return move_player(body, request.app.state.fields, token)
