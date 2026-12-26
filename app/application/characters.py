"""계정 정보와 선택 캐릭터 삭제. 연결과 커밋은 호출자가 관리한다."""

from psycopg.types.json import Jsonb

from app import rule_codes
from app.application.sessions import lock_roster, lock_session, switch_selection
from app.channel_jobs import database_time
from app.rule_errors import require


def me(db, token):
    session = lock_session(db, token)
    selected = db.execute(
        "SELECT player_id FROM game.story_characters WHERE owner_id=%s AND selected", (session["user_id"],)
    ).fetchone()
    if selected:
        session, player, _ = lock_roster(db, token)
        session["user_id"] = player["id"]
    return dict(ok=True, **session)


def delete_world_character(db, body, token):
    session, current, rows = lock_roster(db, token)
    owner = session["user_id"]
    target = body.characterId
    require(
        (current["id"], session["generation"]) == (body.fromPlayerId, body.generation),
        rule_codes.SESSION_EXPIRED,
        "선택한 플레이어가 변경되었습니다.",
        409,
    )
    world = next((r for r in rows if r["id"] == target and r["season_id"] == "@world"), None)
    require(
        world and target != owner and world["open_world_player_id"] == target,
        rule_codes.STATE_CHANGED,
        "삭제 대상이 변경되었습니다.",
        409,
    )
    data = world["data"]
    require(
        data.get("openWorldOnly") is True and data["name"] == body.confirmation,
        rule_codes.INVALID_STATE,
        "삭제할 오픈월드 캐릭터 이름을 확인하세요.",
    )
    require(
        not world["active"] and not data.get("battleId") and not data.get("partyId"),
        rule_codes.INVALID_STATE,
        "기존 세션과 전투, 파티를 종료한 뒤 삭제하세요.",
    )
    now = database_time(db)
    loan = db.execute(
        """SELECT 1 FROM game.player_loans WHERE
        (source_player_id=%s OR borrower_account_id=%s) AND expires_at>%s""",
        (target, target, now),
    ).fetchone()
    require(not loan, rule_codes.INVALID_STATE, "대여가 종료된 뒤 삭제하세요.")
    if current == world:
        source = [
            r
            for r in rows
            if not r["data"].get("openWorldOnly")
            and r["data"]["achievementSeasonId"] == data.get("fpSourceSeason")
        ]
        require(
            len(source) == 1 and not source[0]["active"] and not source[0]["data"].get("battleId"),
            rule_codes.INVALID_STATE,
            "복귀할 시즌 캐릭터를 확인하세요.",
        )
        current = source[0]
        fp = ("fp", "fpLoginDate", "fpUpdatedAt", "fpPrecisionPolicyVersion", "fpFractionHundredths")
        db.execute(
            "UPDATE game.players SET data=data || %s WHERE id=%s",
            (Jsonb({k: data[k] for k in fp if k in data}), current["id"]),
        )
        switch_selection(db, session, current)
    db.execute("DELETE FROM game.guild_recruitments WHERE owner_player_id=%s", (target,))
    db.execute(
        """UPDATE game.players SET data=(data-'openWorldOnly') || %s WHERE id=%s""",
        (Jsonb(dict(name=None, deletedAt=now)), target),
    )
    archived = db.execute(
        """UPDATE game.story_characters SET season_id='@deleted:' || player_id
        WHERE owner_id=%s AND player_id=%s AND season_id='@world' AND NOT selected""",
        (owner, target),
    )
    cleared = db.execute(
        """UPDATE game.cognito_players SET open_world_player_id=NULL
        WHERE player_id=%s AND open_world_player_id=%s""",
        (owner, target),
    )
    require(
        archived.rowcount == cleared.rowcount == 1,
        rule_codes.STATE_CHANGED,
        "캐릭터 상태가 변경되었습니다.",
        409,
    )
    return dict(user_id=current["id"], generation=session["generation"])
