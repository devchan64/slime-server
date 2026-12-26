"""길드 현장 모집, 대여 계약과 전투 참가 자격 조회."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.application import guild
from app.application.guild import PAGE as PAGE
from app.application.guild import city_for as city_for
from app.application.guild import create_contract as create_contract
from app.application.guild import lock_candidate as lock_candidate
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.db import connect
from app.loan_formation import NOVICE as NOVICE
from app.loan_formation import catalog as catalog
from app.loan_formation import eligible as eligible
from app.loan_formation import growth_status as growth_status
from app.loan_formation import project_formation as project_formation
from app.loan_formation import selected_loans as selected_loans
from app.loan_formation import source_kind as source_kind
from app.loan_formation import total_cp as total_cp
from app.player_rest import rested as rested
from app.postgres_game_party import Command
from app.postgres_game_players import access_token
from app.domain.vitality import recovery_hundredths as recovery_hundredths

router = APIRouter()


class Registration(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    registered: bool
    expectedVersion: int = Field(ge=0)


class Candidate(Command):
    playerId: str = Field(pattern=r"^(?:[a-z0-9]{1,40}|guild:novice)$")


@router.get("/v1/game/guild-recruitments")
def registrations(token=Depends(access_token)):
    with connect() as db:
        return guild.registrations(db, token)


@router.post("/v1/game/guilds/{facility}/registration")
def register(facility: str, body: Registration, request: Request, token=Depends(access_token)):
    with connect() as db:
        return guild.register(db, facility, body, request.app.state.fields, token)


@router.get("/v1/game/guilds/{facility}/party-candidates")
@router.get("/v2/game/guilds/{facility}/party-candidates")
def candidates(
    facility: str,
    request: Request,
    after: str = Query("", max_length=40, pattern="^[a-z0-9]*$"),
    token=Depends(access_token),
):
    with connect() as db:
        return guild.candidates(db, facility, request.app.state.fields, after, token)


@router.get("/v1/game/borrowed-party/participation")
def participation(request: Request, token=Depends(access_token)):
    with connect() as db:
        _, p, _ = lock_roster(db, token)
        now = database_time(db)
        eligible_rows, excluded = project_formation(db, p, now, request.app.state.fields)
        participants = [member for _, _, member in eligible_rows]
        return dict(serverTime=now, participants=participants, excluded=excluded)


@router.post("/v1/game/guilds/{facility}/party-members")
@router.post("/v2/game/guilds/{facility}/party-members")
def add(facility: str, body: Candidate, request: Request, token=Depends(access_token)):
    payload = dict(body.model_dump(mode="json"), facilityId=facility, removedLoanId=None)
    with connect() as db:
        return guild.add(db, facility, body, request.app.state.fields, token, payload)


@router.get("/v1/game/loans")
@router.get("/v2/players/me/loans")
def loans(request: Request, after: UUID | None = None, token=Depends(access_token)):
    with connect() as db:
        return guild.loans(db, request.app.state.fields, after, token)
