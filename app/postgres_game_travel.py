"""선택된 플레이어의 맵 전환, 경비센터 발급, 가람편 입력."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app import postgres_game_story as story
from app import field_story_art, world_commands
from app import field_story
from app.application.sessions import lock_roster
from app.application.travel import admitted as admitted
from app.application.travel import execute as execute
from app.application.travel import guard_quote as guard_quote
from app.application.travel import issue as issue
from app.application.travel import source as source
from app.battle_commands import Command
from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game_economy import barter
from app.postgres_game_players import access_token
from app.story_release import portraits, read_image, story_root

router = APIRouter()
Token = Annotated[str, Depends(access_token)]


class Transition(Command):
    connectionId: str = Field(min_length=1, max_length=80)
    destinationChannelId: str | None = Field(default=None, min_length=1, max_length=100)


class WorldDestination(Command):
    mapId: str | None = Field(min_length=1, max_length=100)
    expectedRevision: int = Field(strict=True, ge=0)


@router.post("/v1/maps/destination")
def change_destination(body: WorldDestination, request: Request, token: Token):
    return execute(token, request.app.state.fields, body, world_commands.DESTINATION)


class Payment(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    cashP: int = Field(ge=0)
    materials: dict[str, Annotated[int, Field(gt=0)]] = Field(min_length=1)


class Purchase(Command):
    policyVersion: int = Field(strict=True, ge=1)
    priceP: int = Field(strict=True, ge=1)
    quotedExpiresAt: float = Field(strict=True, ge=0, allow_inf_nan=False)
    payment: Payment | None = None


class Story(Command):
    action: str = Field(min_length=1, max_length=100)
    stepRequestId: str | None = Field(default=None, max_length=160)


@router.post("/v1/maps/transitions")
def transition(body: Transition, request: Request, token: Token):
    return execute(token, request.app.state.fields, body, world_commands.TRANSITION)


@router.get("/v1/maps/current")
def current_map(request: Request, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        return field_story.visible_map(player["data"], source(db, player, request.app.state.fields)["view"])


@router.get("/v1/game/guard-centers/{guard}/traveler-permit-quote")
def quote(guard: str, request: Request, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        field = source(db, player, request.app.state.fields)
        return guard_quote(field, player["data"], guard, database_time(db))


@router.post("/v1/game/guard-centers/{guard}/traveler-permit-purchases")
@router.post("/v2/game/guard-centers/{guard}/traveler-permit-purchases")
def purchase(guard: str, body: Purchase, request: Request, token: Token):
    return execute(token, request.app.state.fields, body, world_commands.PERMIT, guard)


@router.get("/v1/game/story/opening")
def opening():
    return story.opening()


@router.post("/v1/game/story/prologue")
def prologue(body: Story, request: Request, token: Token):
    return execute(token, request.app.state.fields, body, world_commands.STORY)


@router.get("/v1/game/story/illustrations/{asset}")
def illustration(asset: str, sha256: str | None = None):
    doc = field_story_art.current()
    root = story_root()
    if asset not in doc["assets"]:
        doc = story.release()[0]
    if asset not in doc["assets"]:
        doc = {"assets": portraits(root)}
    record = doc["assets"].get(asset)
    if not record or (sha256 is not None and record["sha256"] != sha256):
        raise HTTPException(404, "등록된 삽화가 없습니다.")
    try:
        data = read_image(doc, asset, root)
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "삽화 원본을 확인하세요.") from exc
    cache = "public, max-age=31536000, immutable" if sha256 else "no-cache"
    return Response(data, media_type="image/webp", headers={"Cache-Control": cache})


@router.post("/v1/game/guard-centers/{guard}/traveler-permit-barter-quote")
def barter_quote(guard: str, body: Payment, request: Request, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        field = source(db, player, request.app.state.fields)
        q = guard_quote(field, player["data"], guard, database_time(db))
        return dict(q, payment=barter(player["data"], body, q["priceP"]))
