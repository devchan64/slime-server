"""플레이어와 채널 순으로 잠그고 이동·조우·영수증을 함께 확정한다."""
from app import world_fields

import hashlib

from app import channel_jobs, rule_codes
from app.application import account_field_points
from app.application.battle_turn import aggro
from app.application.player_view import snapshot
from app.application.world_access import require_season_action, replay_state
from app.application.receipts import RESULT, previous_command
from app.application.sessions import lock_roster
from app.db import connect
from app.field_movement import can_step, charge
from app.repositories.commands import record_command
from app.repositories.players import append_state, save_progress
from app.rule_errors import require
from app.domain import game_states
from slime_engine.facing import facing_toward
from app.domain.player import advance_cursor, advance_version

FIELD_MOVE = "field_move"


def move_player(body, fields, token):
    """재전송 시 이동 비용과 조우를 다시 계산하지 않는다."""
    rid = str(body.requestId)
    digest = hashlib.sha256((FIELD_MOVE + ":" + body.model_dump_json()).encode()).hexdigest()
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        pid, data = player["id"], player["data"]
        prior = previous_command(db, pid, rid, digest, kind=FIELD_MOVE)
        if prior:
            return replay_state(player, prior[RESULT])
        require(
            data.get("version") == body.expectedVersion, rule_codes.STALE_STATE, "최신 상태를 조회하세요."
        )
        require(
            data.get("mode") == game_states.PLAYER_FIELD
            and not data.get("battleId")
            and not data.get("fieldRestStartedAt")
            and not data.get("healthRecoveryPending")
            and not player["active"],
            rule_codes.INVALID_STATE,
            "기존 서버 세션이 종료된 필드에서만 이동할 수 있습니다.",
        )
        row = db.execute(
            """SELECT d.map_definition_id AS name,c.data FROM game.channel_directory d
            JOIN game.channels c ON c.id=d.channel_id WHERE c.id=%s AND c.data->>'status'='OPEN'
            AND c.data->>'mapDefinitionId'=d.map_definition_id FOR UPDATE OF c""",
            (player["channel"],),
        ).fetchone()
        fields = world_fields.for_player(fields, data)
        field = row and fields.get(row["name"])
        require(field, rule_codes.WORLD_UNAVAILABLE, "필드 이동 원장이 준비되지 않았습니다.")
        now = channel_jobs.database_time(db)
        require_season_action(player, now)
        require(
            now - data.get("movedAt", 0) >= 0.25, rule_codes.MOVE_TOO_FAST, "이동 간격이 너무 짧습니다.", 429
        )
        account_field_points.require_field_action(db, player, now)
        pos = body.position.model_dump()
        require(
            can_step(field, data["position"], pos),
            rule_codes.UNREACHABLE,
            "인접한 통행 가능 셀을 선택하세요.",
        )
        from app.postgres_game_recovery import settle, sync_town

        settle(player, fields, now)
        data.pop("fieldRestStartedAt", None)
        if not data.get("townRecoveryMapId"):
            data.pop("fieldRestSettledAt", None)
        sync_town(data, fields, now)
        with account_field_points.for_command(db, player):
            charge(field, row["name"], data, pos, now, rid)
        data.update(
            fieldFacing=facing_toward(data["position"], pos), position=pos, lastPosition=pos, movedAt=now
        )
        # 조우는 이동 후 버전으로 시작한다. 커서는 조우 처리가 끝난 뒤 한 번만 전진한다.
        advance_version(data)
        aggro(db, player, field, row["data"], now, fields)
        advance_cursor(player)
        save_progress(db, pid, data)
        state = snapshot(db, session, player)
        require(
            state["channelStatus"] == game_states.CHANNEL_OPEN
            and state["channel"]["mapDefinitionId"] == row["name"],
            rule_codes.WORLD_UNAVAILABLE,
            "채널 상태가 변경되었습니다.",
        )
        result = dict(
            state=state,
            ok=True,
            kind=FIELD_MOVE,
            requestId=rid,
            version=data["version"],
            cursor=player["head"],
        )
        record_command(db, pid, rid, digest, result, now)
        append_state(db, player, state, now)
        return result
