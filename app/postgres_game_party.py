"""기존 온라인 파티 정리와 계약을 보존하는 대여 편성 해제."""

import hashlib
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from app import rule_codes
from app.application import party_loans
from app.application.party import operation as operation
from app.application.party import public_receipt as public_receipt
from app.application.party import save_player as save_player
from app.application.party import update_party as update_party
from app.application.player_view import snapshot
from app.application.receipts import previous_social_command
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game_players import access_token
from app.repositories.commands import record_command
from app.rule_errors import require

router = APIRouter(prefix="/v1/game")


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    expectedVersion: int = Field(strict=True, ge=0)


class Party(Command):
    action: Literal["CREATE", "INVITE", "ACCEPT", "LEAVE", "KICK", "DISBAND"]
    targetId: str | None = Field(default=None, max_length=40)
    invitationId: UUID | None = None


@router.post("/party/commands")
def party_command(body: Party, token=Depends(access_token)):
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        require(
            body.action in ("LEAVE", "KICK", "DISBAND"),
            rule_codes.ONLINE_PARTY_UNAVAILABLE,
            "온라인 파티 생성과 초대는 지원하지 않습니다.",
        )
        require(not player["active"], rule_codes.INVALID_STATE, "기존 세션을 종료하세요.")
        pid = player["id"]
        rid = str(body.requestId)
        fingerprint = hashlib.sha256(("party:" + body.model_dump_json()).encode()).hexdigest()
        if not previous_social_command(db, pid, rid, fingerprint):
            require(
                player["data"]["version"] == body.expectedVersion,
                rule_codes.VERSION_CONFLICT,
                "상태를 갱신하세요.",
            )
            update_party(db, player, body)
            record_command(db, pid, rid, fingerprint, dict(ok=True), database_time(db))
        return dict(ok=True, state=snapshot(db, session, player))


@router.get("/borrowed-party-results/{formation_request_identifier}")
def formation_result(formation_request_identifier: UUID, token=Depends(access_token)):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        record = operation(db, player["id"], formation_request_identifier)
        require(record, rule_codes.PARTY_FORMATION_NOT_FOUND, "확정된 파티 편성 기록이 없습니다.", 404)
        return public_receipt(record["receipt"])


@router.post("/borrowed-party/{borrowed_loan_identifier}/remove")
def remove(borrowed_loan_identifier: UUID, body: Command, token=Depends(access_token)):
    loan = str(borrowed_loan_identifier)
    request = dict(body.model_dump(mode="json"), facilityId=None, removedLoanId=loan)
    with connect() as db:
        return party_loans.remove(db, body, token, loan, request)
