"""PostgreSQL 게임 세션에 귀속되는 맵·전투 채팅."""

import asyncio
import hashlib
import json
import os
import secrets
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response, WebSocket, WebSocketDisconnect
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from app.channel_jobs import database_time
from app.db import connect
from app.postgres_accounts import account_owner
from app.postgres_game import FORMAT
from app.postgres_game_combat import FORMAT as SOLO
from app.postgres_game_players import access_token, live_session, lock_session, selected_roster, snapshot
from app.rule_errors import RuleError, require

from app.postgres_game_spectating import room_messages, routes

router = APIRouter()
router.include_router(routes(access_token))


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    expectedVersion: int = Field(strict=True, ge=0)
    text: str = Field(min_length=1, max_length=200)


class SpectatorMessage(Message):
    battleId: UUID


def policy(api):
    if getattr(api.state, "official_chat", False):
        from slime_security import chat

        return chat


def digest(api, secret):
    adapter = policy(api)
    return "pg:" + (adapter.ticket_digest(secret) if adapter else hashlib.sha256(secret.encode()).hexdigest())


def room_context(db, session, write=False):
    owner = session["user_id"]
    selected = db.execute(
        "SELECT player_id FROM game.story_characters WHERE owner_id=%s AND selected", (owner,)
    ).fetchone()
    player = None
    if not selected:
        player = db.execute(
            """SELECT id,channel,epoch,data FROM game.players
            WHERE id=%s AND data->>'format'=%s FOR UPDATE""",
            (owner, FORMAT),
        ).fetchone()
    if player:
        require(account_owner(db, owner) == owner, "FORBIDDEN", "본인 캐릭터만 사용할 수 있습니다.", 403)
        map_id = player["channel"]
        battle = None
    else:
        require(
            selected or db.execute("SELECT 1 FROM game.players WHERE id=%s", (owner,)).fetchone(),
            "INVALID_STATE",
            "맵에 먼저 입장하세요.",
        )
        _, player, _ = selected_roster(db, session)
        data = player["data"]
        battle = data.get("battleId")
        require(
            not player["active"] and data.get("mode") == ("IN_BATTLE" if battle else "FIELD"),
            "INVALID_STATE",
            "맵에 먼저 입장하세요.",
        )
        directory = db.execute(
            "SELECT map_definition_id FROM game.channel_directory WHERE channel_id=%s", (player["channel"],)
        ).fetchone()
        require(directory, "INVALID_STATE", "채널을 확인하세요.")
        map_id = directory["map_definition_id"]
    lock = " FOR UPDATE" if write else ""
    channel = db.execute("SELECT data FROM game.channels WHERE id=%s" + lock, (player["channel"],)).fetchone()
    require(
        channel
        and (
            channel["data"].get("status") == "OPEN"
            if player["data"].get("format") == FORMAT
            else channel["data"].get("mapDefinitionId") == map_id
        ),
        "INVALID_STATE",
        "채널을 확인하세요.",
    )
    room = channel
    if battle:
        room = db.execute(
            "SELECT data FROM game.battles WHERE id=%s AND channel=%s" + lock, (battle, player["channel"])
        ).fetchone()
        require(
            room
            and room["data"].get("format") == SOLO
            and room["data"].get("status") == "ACTIVE"
            and player["id"] in room["data"].get("participants", []),
            "INVALID_STATE",
            "전투 참가자가 아닙니다.",
        )
    scope = dict(
        playerId=player["id"],
        generation=session["generation"],
        epoch=player["epoch"],
        room="battle:" + battle if battle else "map:" + player["channel"],
        mapId=map_id,
    )
    return scope, player, room["data"].get("messages", [])


def player_context(token):
    with connect() as db:
        return room_context(db, lock_session(db, token))[0]


async def authorization(api, scope):
    client = getattr(api.state, "sponsor_service_client", None)
    if client and client.service_is_ready:
        check = getattr(api.state, "chat_authorizer", None)
        require(check, "UNAVAILABLE", "채팅 권한을 확인할 수 없습니다.", 503)
        return await check(client, scope)


def append(db, scope, player, messages, body, now):
    pid = player["id"]
    data = player["data"]
    key = str(body.requestId)
    fingerprint = hashlib.sha256(
        ("chat:" + json.dumps(scope, sort_keys=True) + body.model_dump_json()).encode()
    ).hexdigest()
    prior = db.execute(
        "SELECT hash,result FROM game.commands WHERE player=%s AND request_id=%s", (pid, key)
    ).fetchone()
    if prior:
        require(prior["hash"] == fingerprint, "REQUEST_CONFLICT", "이미 사용한 요청입니다.")
        return prior["result"]
    require(data["version"] == body.expectedVersion, "VERSION_CONFLICT", "상태를 갱신하세요.")
    require(now - data.get("chattedAt", 0) >= 2, "CHAT_TOO_FAST", "채팅은 2초 간격으로 전송하세요.", 429)
    battle = data.get("battleId")
    name = data.get("name") or "여행자-" + hashlib.sha256(pid.encode()).hexdigest()[:8]
    message = dict(id=str(uuid4()), kind="USER", name=name, text=body.text, at=now, battleId=battle)
    history = [m for m in messages if m["at"] > now - 86400][-199:] + [message]
    query = (
        "UPDATE game.battles SET data=jsonb_set(data,'{messages}',%s) WHERE id=%s"
        if battle
        else "UPDATE game.channels SET data=jsonb_set(data,'{messages}',%s) WHERE id=%s"
    )
    if isinstance(body, SpectatorMessage):
        query = "UPDATE game.battles SET data=jsonb_set(data,'{spectatorMessages}',%s) WHERE id=%s"
        battle = str(body.battleId)
        history = history[-50:]
    db.execute(query, (Jsonb(history), battle or player["channel"]))
    db.execute("UPDATE game.players SET data=jsonb_set(data,'{chattedAt}',%s) WHERE id=%s", (Jsonb(now), pid))
    result = dict(ok=True, messageId=message["id"])
    db.execute(
        "INSERT INTO game.commands(player,request_id,hash,result,created) VALUES (%s,%s,%s,%s,%s)",
        (pid, key, fingerprint, Jsonb(result), now),
    )
    return result


def transaction(api, expected, grant, token=None, body=None, ticket=None, spectator=None):
    with connect() as db:
        session = (
            lock_session(db, token)
            if token
            else live_session(db, expected["playerId"], expected["generation"])
        )
        scope, player, messages = room_context(db, session, body is not None)
        now = database_time(db)
        require(scope == expected, "INVALID_STATE", "채팅방이 변경되었습니다.", 403)
        client = getattr(api.state, "sponsor_service_client", None)
        require(
            bool(client and client.service_is_ready) == bool(grant) and (not grant or grant[1] > now),
            "ACCESS_CHANGED",
            "채팅 권한을 다시 확인하세요.",
            403,
        )
        if spectator:
            messages = room_messages(db, player, spectator, body is not None)
            if body is None:
                return dict(
                    entries=[
                        {k: m[k] for k in ("id", "at", "name", "text")}
                        for m in messages
                        if m["at"] > now - 86400
                    ]
                )
        reference = grant[0] if grant else None
        if ticket is not None:
            require(
                reference == ticket["access_reference"], "INVALID_TICKET", "입장 권한이 변경되었습니다.", 403
            )
            visible = [
                {k: m[k] for k in ("id", "name", "kind", "text", "at", "battleId") if k in m}
                for m in messages
                if m.get("battleId") == player["data"].get("battleId")
                and m["at"] > now - 86400
                and (m.get("kind") == "USER" or ("kind" not in m and m.get("name") != "시스템"))
            ]
            return dict(
                type="chat",
                room=scope["room"],
                generation=scope["generation"],
                epoch=scope["epoch"],
                messages=visible[-50:],
            )
        if body is not None:
            result = append(db, scope, player, messages, body, now)
            if player["data"].get("format") != FORMAT:
                result["state"] = snapshot(db, session, player)
            return result
        adapter = policy(api)
        secret = adapter.issue_ticket() if adapter else secrets.token_urlsafe(32)
        db.execute(
            "DELETE FROM game.chat_tickets WHERE expires<=%s OR (player=%s AND hash LIKE 'pg:%%')",
            (now, player["id"]),
        )
        db.execute(
            """INSERT INTO game.chat_tickets(hash,player,generation,epoch,room,map_id,access_reference,expires)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                digest(api, secret),
                player["id"],
                scope["generation"],
                scope["epoch"],
                scope["room"],
                scope["mapId"],
                reference,
                now + 30,
            ),
        )
        return dict(ticket=secret)


async def submit(api, token, body=None, spectator=None):
    # 외부 서비스 응답을 기다리는 동안 DB 잠금을 유지하지 않는다.
    scope = await run_in_threadpool(player_context, token)
    grant = await authorization(api, scope)
    return await run_in_threadpool(transaction, api, scope, grant, token, body, spectator=spectator)


@router.post("/v1/game/messages")
async def send(request: Request, body: Message, token=Depends(access_token)):
    require(body.text.strip() and body.text.isprintable(), "INVALID_MESSAGE", "채팅 내용을 확인하세요.", 422)
    return await submit(request.app, token, body)


@router.post("/v1/game/spectating/messages")
async def spectator_send(request: Request, body: SpectatorMessage, token=Depends(access_token)):
    require(body.text.strip() and body.text.isprintable(), "INVALID_MESSAGE", "채팅 내용을 확인하세요.", 422)
    return await submit(request.app, token, body, str(body.battleId))


@router.get("/v1/game/spectating/{battle_id}/messages")
async def spectator_read(request: Request, battle_id: UUID, response: Response, token=Depends(access_token)):
    response.headers["Cache-Control"] = "no-store"
    return await submit(request.app, token, spectator=str(battle_id))


@router.post("/v1/chat/tickets")
async def issue(request: Request, response: Response, token=Depends(access_token)):
    response.headers["Cache-Control"] = "no-store"
    return await submit(request.app, token)


def consume(api, secret):
    with connect() as db:
        row = db.execute(
            """DELETE FROM game.chat_tickets WHERE hash=%s AND expires>extract(epoch FROM clock_timestamp())
            RETURNING player,generation,epoch,room,map_id,access_reference""",
            (digest(api, secret),),
        ).fetchone()
        require(row, "INVALID_TICKET", "다시 접속하세요.", 401)
        return row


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
            "INVALID_PROTOCOL",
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
                require(incoming == {"type": "heartbeat"}, "INVALID_PROTOCOL", "연결 형식을 확인하세요.")
                last = loop.time()
    except WebSocketDisconnect:
        return
    except (RuleError, ValueError, KeyError, asyncio.TimeoutError):
        pass
    await ws.close(1008)
