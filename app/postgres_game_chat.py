"""PostgreSQL 게임 세션에 귀속되는 맵·전투 채팅."""

import asyncio
import os
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from starlette.concurrency import run_in_threadpool

from app import rule_codes
from app.application.chat import append as append
from app.application.chat import room_context as room_context
from app.application.chat_access import consume as consume
from app.application.chat_access import digest as digest
from app.application.chat_access import policy as policy
from app.application.chat_access import transaction as transaction
from app.application.sessions import lock_session
from app.chat_commands import Message as Message
from app.chat_commands import SpectatorMessage as SpectatorMessage
from app.db import connect
from app.postgres_game_players import access_token
from app.postgres_game_spectating import routes
from app.rule_errors import RuleError, require

router = APIRouter()
router.include_router(routes(access_token))


def player_context(token):
    with connect() as db:
        return room_context(db, lock_session(db, token))[0]


async def authorization(api, scope):
    client = getattr(api.state, "sponsor_service_client", None)
    if client and client.service_is_ready:
        check = getattr(api.state, "chat_authorizer", None)
        require(check, rule_codes.UNAVAILABLE, "채팅 권한을 확인할 수 없습니다.", 503)
        return await check(client, scope)


async def submit(api, token, body=None, spectator=None):
    # 외부 서비스 응답을 기다리는 동안 DB 잠금을 유지하지 않는다.
    scope = await run_in_threadpool(player_context, token)
    grant = await authorization(api, scope)
    return await run_in_threadpool(transaction, api, scope, grant, token, body, spectator=spectator)


@router.post("/v1/game/messages")
async def send(request: Request, body: Message, token=Depends(access_token)):
    require(
        body.text.strip() and body.text.isprintable(),
        rule_codes.INVALID_MESSAGE,
        "채팅 내용을 확인하세요.",
        422,
    )
    return await submit(request.app, token, body)


@router.post("/v1/game/spectating/messages")
async def spectator_send(request: Request, body: SpectatorMessage, token=Depends(access_token)):
    require(
        body.text.strip() and body.text.isprintable(),
        rule_codes.INVALID_MESSAGE,
        "채팅 내용을 확인하세요.",
        422,
    )
    return await submit(request.app, token, body, str(body.battleId))


@router.get("/v1/game/spectating/{battle_id}/messages")
async def spectator_read(request: Request, battle_id: UUID, response: Response, token=Depends(access_token)):
    response.headers["Cache-Control"] = "no-store"
    return await submit(request.app, token, spectator=str(battle_id))


@router.post("/v1/chat/tickets")
async def issue(request: Request, response: Response, token=Depends(access_token)):
    response.headers["Cache-Control"] = "no-store"
    return await submit(request.app, token)


@router.websocket("/v1/chat/realtime")
async def realtime(ws: WebSocket):
    adapter = policy(ws.app)
    origin = ws.headers.get("origin")
    allowed = {v.strip() for v in os.getenv("SLIME_REALTIME_ORIGINS", "").split(",") if v.strip()}
    if not (adapter.origin_allowed(origin, allowed) if adapter else origin is None or origin in allowed):
        await ws.close(1008)
        return
    await ws.accept()
    try:
        hello = await asyncio.wait_for(ws.receive_json(), 5)
        require(
            isinstance(hello, dict)
            and set(hello) == {"ticket", "protocolVersion"}
            and type(hello["protocolVersion"]) is int
            and hello["protocolVersion"] == 2
            and isinstance(hello["ticket"], str)
            and 1 <= len(hello["ticket"]) <= 256
            and (not adapter or adapter.valid_hello(hello)),
            rule_codes.INVALID_PROTOCOL,
            "연결 형식을 확인하세요.",
        )
        ticket = await run_in_threadpool(consume, ws.app, hello["ticket"])
        scope = dict(
            playerId=ticket["player"],
            generation=ticket["generation"],
            epoch=ticket["epoch"],
            room=ticket["room"],
            mapId=ticket["map_id"],
        )
        previous = None
        loop = asyncio.get_running_loop()
        last = loop.time()
        while loop.time() - last < 30:
            grant = await authorization(ws.app, scope)
            frame = await run_in_threadpool(transaction, ws.app, scope, grant, ticket=ticket)
            if frame != previous:
                await asyncio.wait_for(ws.send_json(frame), 3)
                previous = frame
            deadline = loop.time() + 1
            while loop.time() < deadline:
                try:
                    incoming = await asyncio.wait_for(ws.receive_json(), deadline - loop.time())
                except asyncio.TimeoutError:
                    break
                require(
                    incoming == {"type": "heartbeat"}, rule_codes.INVALID_PROTOCOL, "연결 형식을 확인하세요."
                )
                last = loop.time()
    except WebSocketDisconnect:
        return
    except (RuleError, ValueError, KeyError, asyncio.TimeoutError):
        pass
    await ws.close(1008)
