"""관전 자격과 채팅방 접근을 검사하고 관전 상태를 저장한다."""

import hashlib
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app import rule_codes
from app.application.world_access import require_current_channel
from app.application.receipts import previous_social_command
from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game_combat import FORMAT
from app.repositories.commands import record_command
from app.repositories.players import save_progress
from app.rule_errors import require
from app.spectator_view import matches
from app.domain import game_states
from app.domain.player import advance_player


def active_room(db, player, bid, write=False):
    require_current_channel(player)
    row = db.execute(
        "SELECT data FROM game.battles WHERE id=%s AND channel=%s" + (" FOR UPDATE" if write else ""),
        (bid, player["channel"]),
    ).fetchone()
    b = row and row["data"]
    require(
        b
        and b.get("format") == FORMAT
        and b["status"] == game_states.BATTLE_ACTIVE
        and b["id"] == bid
        and b["channel"] == player["channel"],
        rule_codes.SPECTATING_UNAVAILABLE,
        "현재 진행 중인 전투를 선택하세요.",
    )
    return b


def room_messages(db, player, bid, write):
    data = player["data"]
    require(
        (data.get("mode") == game_states.PLAYER_FIELD and data.get("spectatedBattleId") == bid)
        or (data.get("mode") == game_states.PLAYER_IN_BATTLE and data.get("battleId") == bid),
        rule_codes.SPECTATOR_ROOM_REQUIRED,
        "참가 중이거나 관전 중인 전투에서 대화하세요.",
        403,
    )
    b = active_room(db, player, bid, write)
    require(
        (player["id"] in b["participants"]) == (data["mode"] == game_states.PLAYER_IN_BATTLE),
        rule_codes.SPECTATOR_ROOM_REQUIRED,
        "참가 상태를 확인하세요.",
        403,
    )
    return b.get("spectatorMessages", [])


class Room(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    expectedVersion: int = Field(strict=True, ge=0)
    battleId: UUID


class Watch(Room):
    monsterId: str = Field(min_length=1, max_length=80)


def change(token, body):
    from app.application.player_view import snapshot
    from app.application.sessions import lock_roster

    bid = str(body.battleId)
    key = str(body.requestId)
    fingerprint = hashlib.sha256(("spectate:" + body.model_dump_json()).encode()).hexdigest()
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        pid = player["id"]
        data = player["data"]
        require(
            not player["active"] and data.get("mode") == game_states.PLAYER_FIELD,
            rule_codes.INVALID_STATE,
            "필드에서 관전하세요.",
        )
        if not previous_social_command(db, pid, key, fingerprint):
            require(
                data["version"] == body.expectedVersion, rule_codes.VERSION_CONFLICT, "상태를 갱신하세요."
            )
            if isinstance(body, Watch):
                row = db.execute(
                    "SELECT data FROM game.channels WHERE id=%s FOR SHARE", (player["channel"],)
                ).fetchone()
                b = active_room(db, player, bid, True)
                require(
                    row
                    and row["data"]["status"] == game_states.CHANNEL_OPEN
                    and pid not in b["participants"]
                    and body.monsterId == b["monsterId"]
                    and matches(row["data"], b),
                    rule_codes.SPECTATING_UNAVAILABLE,
                    "현재 진행 중인 전투를 선택하세요.",
                )
                data["spectatedBattleId"] = bid
            else:
                require(
                    data.get("spectatedBattleId") == bid
                    or (data.get("spectatorResult") or {}).get("id") == bid,
                    rule_codes.SPECTATING_UNAVAILABLE,
                    "관전 상태를 확인하세요.",
                )
                data.pop("spectatedBattleId", None)
            data.pop("spectatorResult", None)
            advance_player(player)
            save_progress(db, pid, data)
            record_command(db, pid, key, fingerprint, dict(ok=True), database_time(db))
        return dict(ok=True, state=snapshot(db, session, player))
