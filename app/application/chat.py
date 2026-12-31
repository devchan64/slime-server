"""채팅방 참가 자격을 확인하고 요청별로 한 번만 기록한다."""

import hashlib
import json
from uuid import uuid4

from psycopg.types.json import Jsonb

from app import rule_codes
from app.application.world_access import require_current_channel
from app.application.receipts import RESULT, previous_social_command
from app.application.sessions import selected_roster
from app.chat_commands import SpectatorMessage
from app.postgres_accounts import account_owner
from app.postgres_game import FORMAT
from app.postgres_game_combat import BATTLE_STATUS, FORMAT as SOLO, PARTICIPANTS
from app.repositories.commands import record_command
from app.rule_errors import require
from app.domain import game_states

CHAT_PREFIX = "chat:"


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
        require(
            account_owner(db, owner) == owner, rule_codes.FORBIDDEN, "본인 캐릭터만 사용할 수 있습니다.", 403
        )
        map_id = player["channel"]
        battle = None
    else:
        require(
            selected or db.execute("SELECT 1 FROM game.players WHERE id=%s", (owner,)).fetchone(),
            rule_codes.INVALID_STATE,
            "맵에 먼저 입장하세요.",
        )
        _, player, _ = selected_roster(db, session)
        data = player["data"]
        battle = data.get("battleId")
        require(
            not player["active"]
            and data.get("mode") == (game_states.PLAYER_IN_BATTLE if battle else game_states.PLAYER_FIELD),
            rule_codes.INVALID_STATE,
            "맵에 먼저 입장하세요.",
        )
        directory = db.execute(
            "SELECT map_definition_id FROM game.channel_directory WHERE channel_id=%s", (player["channel"],)
        ).fetchone()
        require(directory, rule_codes.INVALID_STATE, "채널을 확인하세요.")
        map_id = directory["map_definition_id"]
    require_current_channel(player)
    lock = " FOR UPDATE" if write else ""
    channel = db.execute("SELECT data FROM game.channels WHERE id=%s" + lock, (player["channel"],)).fetchone()
    require(
        channel
        and (
            channel["data"].get("status") == game_states.CHANNEL_OPEN
            if player["data"].get("format") == FORMAT
            else channel["data"].get("mapDefinitionId") == map_id
        ),
        rule_codes.INVALID_STATE,
        "채널을 확인하세요.",
    )
    room = channel
    if battle:
        # 웹은 채팅방 승인 후 READY를 보낸다. 준비 중에는 참가자의 읽기 연결만 허용한다.
        room = db.execute(
            "SELECT data FROM game.battles WHERE id=%s AND channel=%s" + lock, (battle, player["channel"])
        ).fetchone()
        require(
            room
            and room["data"].get("format") == SOLO
            and (room["data"].get(BATTLE_STATUS) == game_states.BATTLE_ACTIVE
                 or (not write and room["data"].get(BATTLE_STATUS) == game_states.BATTLE_PREPARING))
            and player["id"] in room["data"].get(PARTICIPANTS, []),
            rule_codes.INVALID_STATE,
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


def append(db, scope, player, messages, body, now):
    pid = player["id"]
    data = player["data"]
    key = str(body.requestId)
    fingerprint = hashlib.sha256(
        (CHAT_PREFIX + json.dumps(scope, sort_keys=True) + body.model_dump_json()).encode()
    ).hexdigest()
    prior = previous_social_command(db, pid, key, fingerprint)
    if prior:
        return prior[RESULT]
    require(data["version"] == body.expectedVersion, rule_codes.VERSION_CONFLICT, "상태를 갱신하세요.")
    require(
        now - data.get("chattedAt", 0) >= 2, rule_codes.CHAT_TOO_FAST, "채팅은 2초 간격으로 전송하세요.", 429
    )
    battle = data.get("battleId")
    name = data.get("name") or "여행자-" + hashlib.sha256(pid.encode()).hexdigest()[:8]
    message = dict(
        id=str(uuid4()), kind=game_states.CHAT_USER, name=name, text=body.text, at=now, battleId=battle
    )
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
    record_command(db, pid, key, fingerprint, result, now)
    return result
