"""일회용 티켓으로 기존 플레이어의 공개 필드 상태를 동기화한다."""

import asyncio
import os
import secrets

from fastapi import APIRouter, Depends, Response, WebSocket, WebSocketDisconnect
from psycopg.errors import LockNotAvailable
from starlette.concurrency import run_in_threadpool

from app import rule_codes
from app.application import stream_tickets
from app.application.stream import consume as consume
from app.application.stream import delivery as delivery
from app.application.stream import disconnect as disconnect
from app.application.stream import refresh_connection as refresh_connection
from app.application.stream import socket_presence as socket_presence
from app.application.stream_tickets import ticket_hash as ticket_hash
from app.db import connect
from app.postgres_game_players import access_token
from app.rule_errors import RuleError

HEARTBEAT = "heartbeat"
ACTIVITY = "activity"


router = APIRouter()


@router.post("/v1/realtime/tickets")
def ticket(response: Response, token=Depends(access_token)):
    secret = secrets.token_urlsafe(32)
    try:
        with connect() as db:
            stream_tickets.issue_ticket(db, token, secret)
    except LockNotAvailable:
        # 기존 티켓 교체가 롤백된 뒤 클라이언트가 새 요청으로 다시 인증한다.
        raise RuleError(rule_codes.STATE_CHANGED, "접속 정보를 갱신 중입니다. 다시 시도하세요.") from None
    response.headers["Cache-Control"] = "no-store"
    return dict(ticket=secret, resumeSupported=True, ackSupported=False)


@router.websocket("/v1/realtime")
async def realtime(ws: WebSocket):
    origin = ws.headers.get("origin")
    allowed = {o.strip() for o in os.getenv("SLIME_REALTIME_ORIGINS", "").split(",") if o.strip()}
    if origin is not None and origin not in allowed:
        await ws.close(code=1008)
        return
    await ws.accept()
    grant = None
    try:
        hello = await asyncio.wait_for(ws.receive_json(), 5)
        if (
            not isinstance(hello, dict)
            or set(hello) - {"ticket", "protocolVersion", "resume"}
            or hello.get("protocolVersion") != 2
            or not isinstance(hello.get("ticket"), str)
            or len(hello["ticket"]) != 43
        ):
            raise ValueError
        mark = hello.get("resume")
        if mark is not None and (
            not isinstance(mark, dict)
            or set(mark) != {"generation", "epoch", "cursor"}
            or any(type(v) is not int or not 0 <= v < 2**63 for v in mark.values())
        ):
            raise ValueError
        grant = await run_in_threadpool(consume, hello["ticket"])
        version = None
        while True:
            frames, mark, version = await run_in_threadpool(delivery, grant, mark, version)
            for frame in frames:
                await asyncio.wait_for(ws.send_json(frame), 3)
            try:
                message = await asyncio.wait_for(ws.receive_json(), 0.5)
            except asyncio.TimeoutError:
                continue
            if message not in ({"type": HEARTBEAT}, {"type": ACTIVITY}):
                raise ValueError
            head = await run_in_threadpool(
                socket_presence, grant, ws.app.state.fields, message["type"] == ACTIVITY
            )
            await asyncio.wait_for(ws.send_json(dict(type=HEARTBEAT, **head)), 3)
            await asyncio.sleep(0.1)
    except WebSocketDisconnect:
        return
    except (RuleError, ValueError, KeyError, asyncio.TimeoutError):
        await ws.close(code=1008)
    finally:
        if grant:
            await run_in_threadpool(disconnect, grant)
