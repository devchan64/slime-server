"""본인 플레이어의 세이브 슬롯과 복구 신청. 신청 시 검토할 사본을 고정한다."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.application import slot_requests
from app.application.save_slots import (
    capture_player_save_slot as capture_player_save_slot,
)
from app.application.save_slots import (
    lock_approved_restore_payload as lock_approved_restore_payload,
)
from app.application.save_slots import lock_save_slot_owner as lock_save_slot_owner
from app.db import connect
from app.postgres_game_players import access_token

PLAYER_SAVE_ROUTER = APIRouter(prefix="/v1/game/save-slots")
PLAYER_SAVE_V2_ROUTER = APIRouter(prefix="/v2/players/me/save-slots")
ManualSlotName = Literal["manual1", "manual2"]
PlayerSlotName = Literal["auto", "manual1", "manual2"]


class ExpectedSaveRevision(BaseModel):
    expectedRevision: UUID | None


@PLAYER_SAVE_ROUTER.get("")
@PLAYER_SAVE_V2_ROUTER.get("")
def read_player_save_slots(token=Depends(access_token)):
    with connect() as connection:
        return slot_requests.read_player_save_slots(connection, token)


@PLAYER_SAVE_V2_ROUTER.put("/{slot_name}")
@PLAYER_SAVE_ROUTER.put("/{slot_name}")
def store_manual_save_slot(
    slot_name: ManualSlotName, body: ExpectedSaveRevision, token=Depends(access_token)
):
    with connect() as connection:
        return slot_requests.store_manual_save_slot(connection, slot_name, body, token)


@PLAYER_SAVE_V2_ROUTER.post("/{slot_name}/restore-requests")
@PLAYER_SAVE_ROUTER.post("/{slot_name}/restore-requests")
def request_player_save_review(
    slot_name: PlayerSlotName, body: ExpectedSaveRevision, token=Depends(access_token)
):
    with connect() as connection:
        return slot_requests.request_player_save_review(connection, slot_name, body, token)
