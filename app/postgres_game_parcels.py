"""계정 소포 조회·수령과 만료 처리."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from app.application import mailbox as parcel_mailbox
from app.application.parcels import STOCK as STOCK
from app.application.parcels import claim_parcel as claim_parcel
from app.application.parcels import definition as definition
from app.application.parcels import expire as expire
from app.application.parcels import grant as grant
from app.application.parcels import label as label
from app.db import connect
from app.postgres_game_items import Version
from app.postgres_game_players import access_token

router = APIRouter()
Token = Annotated[str, Depends(access_token)]


@router.get("/v1/game/parcels/notice")
@router.get("/v1/accounts/me/parcels/notice")
@router.get("/v2/accounts/me/parcels/notice")
def notice(token: Token):
    with connect() as db:
        return parcel_mailbox.notice(db, token)


@router.get("/v1/accounts/me/parcels")
@router.get("/v2/accounts/me/parcels")
def mailbox(token: Token, after: UUID | None = None, includeNames: bool = False):
    with connect() as db:
        return parcel_mailbox.mailbox(db, token, after, includeNames)


@router.post("/v1/accounts/me/parcels/{parcel}/claim")
@router.post("/v2/accounts/me/parcels/{parcel}/claim")
def claim(parcel: UUID, body: Version, token: Token):
    return claim_parcel(parcel, body.expectedVersion, token)


@router.get("/v1/game/guilds/{facility}/parcels")
def legacy_list(facility: str, token: Token, after: UUID | None = None, includeNames: bool = False):
    return mailbox(token, after, includeNames)


@router.post("/v1/game/guilds/{facility}/parcels/{parcel}/claim")
def legacy_claim(facility: str, parcel: UUID, body: Version, token: Token):
    return claim(parcel, body, token)
