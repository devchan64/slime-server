"""일회용 티켓으로 기존 플레이어의 공개 필드 상태를 동기화한다."""
import asyncio
import hashlib
import os
import secrets

from fastapi import APIRouter, Depends, Response, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from app.db import connect
from app.postgres_game_players import live_session, access_token, lock_roster, selected_roster, snapshot
from app.rule_errors import RuleError, require

router = APIRouter()


def ticket_hash(secret):
    return "field:" + hashlib.sha256(secret.encode()).hexdigest()


@router.post("/v1/realtime/tickets")
def ticket(response: Response, token=Depends(access_token)):
    secret = secrets.token_urlsafe(32)
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        snapshot(db, session, player)
        db.execute("""DELETE FROM game.tickets WHERE (hash LIKE 'field:%%' AND player=%s)
            OR expires<=extract(epoch FROM clock_timestamp())""", (player["id"],))
        db.execute("""INSERT INTO game.tickets(hash,player,generation,expires)
            VALUES (%s,%s,%s,extract(epoch FROM clock_timestamp())+30)""",
            (ticket_hash(secret), player["id"], session["generation"]))
    response.headers["Cache-Control"] = "no-store"
    return dict(ticket=secret, resumeSupported=True, ackSupported=False)


def consume(secret):
    with connect() as db:
        grant = db.execute("""DELETE FROM game.tickets WHERE hash=%s AND expires>extract(epoch FROM clock_timestamp())
            RETURNING player,generation""", (ticket_hash(secret),)).fetchone()
        require(grant, "INVALID_TICKET", "다시 접속하세요.", 401)
        grant["connection"] = "auto:" + secrets.token_hex(24)
        return grant


def refresh_connection(db, grant):
    key = grant.get("connection")
    if not key:
        return
    if grant.get("registered"):
        lease = db.execute("""SELECT expires-extract(epoch FROM clock_timestamp()) AS remaining
            FROM game.tickets WHERE hash=%s""", (key,)).fetchone()
        if lease and lease["remaining"] > 3:
            return
        if not lease or lease["remaining"] <= 0:
            # An interrupted stream cannot revive a previous automatic battle.
            key = grant["connection"] = "auto:" + secrets.token_hex(24)
        else:
            db.execute("DELETE FROM game.tickets WHERE hash=%s", (key,))
    grant["registered"] = True
    db.execute("""INSERT INTO game.tickets(hash,player,generation,expires)
        VALUES (%s,%s,%s,extract(epoch FROM clock_timestamp())+5) ON CONFLICT DO NOTHING""",
        (key, grant["player"], grant["generation"]))


def disconnect(grant):
    with connect() as db:
        db.execute("DELETE FROM game.tickets WHERE hash=%s", (grant["connection"],))


def delivery(grant, resume, last_version):
    pid, generation = grant["player"], grant["generation"]
    with connect() as db:
        session = live_session(db, pid, generation)
        _, player, _ = selected_roster(db, session)
        require(player["id"] == pid, "SESSION_EXPIRED", "캐릭터가 변경되었습니다.", 401)
        refresh_connection(db, grant)
        current = snapshot(db, session, player)
        head, epoch = current["cursor"], current["epoch"]
        mark = dict(generation=generation, epoch=epoch, cursor=head)
        revision = (current["version"], current["members"], current["spectating"], current["storyBattles"],
                    current["spectatorChatRevision"], current["me"].get("spectatorResult"))
        fallback = ([dict(type="snapshot", state=current)], mark, revision)
        if not resume or resume["generation"] != generation or resume["epoch"] != epoch:
            return fallback
        cursor = resume["cursor"]
        if not 0 <= head-cursor <= 32:
            return fallback
        if cursor == head:
            if last_version != revision:
                return fallback
            return [], mark, last_version
        rows = db.execute("""SELECT seq,payload FROM game.events WHERE player=%s AND epoch=%s
                             AND seq>%s AND seq<=%s ORDER BY seq""", (pid, epoch, cursor, head)).fetchall()
        if len(rows) != head-cursor:
            return fallback
        frames = []
        for seq, row in enumerate(rows, cursor+1):
            data = row["payload"]
            if (row["seq"] != seq or data.get("stream") != "field-1" or data.get("cursor") != seq
                    or data.get("generation") != generation or data.get("epoch") != epoch
                    or data.get("me", {}).get("id") != pid or data.get("channel") != current["channel"]):
                return fallback
            # 마지막 이벤트만 최신 형식이어도 중간의 구형 전투 프레임에서 화면이 멈출 수 있다.
            # 구형 정산을 먼저 전송하면 같은 전투의 후속 복원 결과가 중복으로 무시된다.
            latest = current.get("lastResult")
            recorded = data.get("lastResult")
            if (latest and isinstance(recorded, dict) and recorded.get("battleId") == latest.get("battleId")
                    and (recorded != latest or data["me"].get("lastResult") != latest)):
                return fallback
            battle = data.get("battle")
            if battle is not None and (not isinstance(battle, dict) or
                                       not {"field", "log", "tactics", "order", "index"} <= battle.keys()):
                return fallback
            # 구형 중간 프레임의 시트 ID가 외형 분류로 해석되면 전장 배치가 중단된다.
            if battle and any(unit.get("storyOpponent") and
                              (unit.get("appearance") != "human" or not unit.get("sizeClass"))
                              for unit in battle.get("units", [])):
                return fallback
            frames.append(dict(type="state", state={k: v for k, v in data.items() if k != "stream"}))
        # 재조회 시각만 바뀐 경우에도 마지막 상태와 일치하면 이어 보낸다.
        current = dict(current, serverTime=frames[-1]["state"].get("serverTime"))
        if not current["serverTime"] or frames[-1]["state"] != current:
            return fallback
        if last_version is None:
            frames.insert(0, dict(type="resumed", **resume))
        return frames, mark, revision


def socket_presence(grant, fields, activity):
    from app.postgres_game_entry import update_presence

    with connect() as db:
        session = live_session(db, grant["player"], grant["generation"])
        _, player, _ = selected_roster(db, session)
        require(player["id"] == grant["player"], "SESSION_EXPIRED", "캐릭터가 변경되었습니다.", 401)
        update_presence(db, session, player, activity, fields)
        return dict(epoch=player["epoch"], cursor=player["head"], generation=session["generation"])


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
        if (not isinstance(hello, dict) or set(hello) - {"ticket", "protocolVersion", "resume"}
                or hello.get("protocolVersion") != 2 or not isinstance(hello.get("ticket"), str)
                or len(hello["ticket"]) != 43):
            raise ValueError
        mark = hello.get("resume")
        if mark is not None and (not isinstance(mark, dict) or set(mark) != {"generation", "epoch", "cursor"}
                                 or any(type(v) is not int or not 0 <= v < 2**63 for v in mark.values())):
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
            if message not in ({"type": "heartbeat"}, {"type": "activity"}):
                raise ValueError
            head = await run_in_threadpool(socket_presence, grant, ws.app.state.fields, message["type"] == "activity")
            await asyncio.wait_for(ws.send_json(dict(type="heartbeat", **head)), 3)
            await asyncio.sleep(0.1)
    except WebSocketDisconnect:
        return
    except (RuleError, ValueError, KeyError, asyncio.TimeoutError):
        await ws.close(code=1008)
    finally:
        if grant:
            await run_in_threadpool(disconnect, grant)
