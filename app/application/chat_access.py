"""선택 기능의 승인 결과와 현재 방을 재확인한 뒤 채팅 또는 접속권을 기록한다."""

import hashlib
import secrets

from app import rule_codes
from app.application.chat import append, room_context
from app.application.player_view import snapshot
from app.application.sessions import live_session, lock_session
from app.application.spectating import room_messages
from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game import FORMAT
from app.rule_errors import require
from app.domain import game_states


def policy(api):
    if getattr(api.state, "official_chat", False):
        from slime_security import chat

        return chat


def digest(api, secret):
    adapter = policy(api)
    return "pg:" + (adapter.ticket_digest(secret) if adapter else hashlib.sha256(secret.encode()).hexdigest())


def transaction(api, expected, grant, token=None, body=None, ticket=None, spectator=None):
    with connect() as db:
        session = (
            lock_session(db, token)
            if token
            else live_session(db, expected["playerId"], expected["generation"])
        )
        scope, player, messages = room_context(db, session, body is not None)
        now = database_time(db)
        require(scope == expected, rule_codes.INVALID_STATE, "채팅방이 변경되었습니다.", 403)
        client = getattr(api.state, "sponsor_service_client", None)
        require(
            bool(client and client.service_is_ready) == bool(grant) and (not grant or grant[1] > now),
            rule_codes.ACCESS_CHANGED,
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
                reference == ticket["access_reference"],
                rule_codes.INVALID_TICKET,
                "입장 권한이 변경되었습니다.",
                403,
            )
            visible = [
                {k: m[k] for k in ("id", "name", "kind", "text", "at", "battleId") if k in m}
                for m in messages
                if m.get("battleId") == player["data"].get("battleId")
                and m["at"] > now - 86400
                and (
                    m.get("kind") == game_states.CHAT_USER or ("kind" not in m and m.get("name") != "시스템")
                )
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


def consume(api, secret):
    with connect() as db:
        row = db.execute(
            """DELETE FROM game.chat_tickets WHERE hash=%s AND expires>extract(epoch FROM clock_timestamp())
            RETURNING player,generation,epoch,room,map_id,access_reference""",
            (digest(api, secret),),
        ).fetchone()
        require(row, rule_codes.INVALID_TICKET, "다시 접속하세요.", 401)
        return row
