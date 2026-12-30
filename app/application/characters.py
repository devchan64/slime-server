"""계정 정보와 선택 캐릭터 삭제. 연결과 커밋은 호출자가 관리한다."""

from psycopg.types.json import Jsonb

from app import rule_codes
from app.domain import game_states, world_channels, world_season
from app.application import world_navigation
from app.application.sessions import lock_roster, lock_session, switch_selection
from app.channel_jobs import database_time
from app.player_rest import MODE
from app.rule_errors import RuleError, require
from app.repositories.players import PLAYER_ID


WORLD_SLOT = "@world"


def me(db, token):
    session = lock_session(db, token)
    selected = db.execute(
        "SELECT player_id FROM game.story_characters WHERE owner_id=%s AND selected", (session["user_id"],)
    ).fetchone()
    if selected:
        session, player, _ = lock_roster(db, token)
        session["user_id"] = player["id"]
    return dict(ok=True, **session)


def register_story_character(db, owner_id, season_id, player):
    """추가 캐릭터를 생성한 트랜잭션에서 계정에 연결한다. 실패 시 생성과 선택도 취소된다."""
    db.execute(
        "INSERT INTO game.story_characters(owner_id,season_id,player_id) VALUES (%s,%s,%s)",
        (owner_id, season_id, player[PLAYER_ID]),
    )


def bind_world_character(db, owner, target):
    """생성과 같은 트랜잭션에서 빈 계정 슬롯에만 연결한다. 중복이면 명단 등록도 취소된다."""
    register_story_character(db, owner, WORLD_SLOT, target)
    update = db.execute(
        """UPDATE game.cognito_players SET open_world_player_id=%s
           WHERE player_id=%s AND open_world_player_id IS NULL""", (target[PLAYER_ID], owner))
    require(update.rowcount == 1, rule_codes.STATE_CHANGED, "캐릭터 목록을 갱신하세요.", 409)
    target["season_id"] = WORLD_SLOT


def require_settled_contracts(db, target, now):
    """명단 잠금 중 확인한다. 대여 기한이 지나도 전투 정산이 끝날 때까지 소유 기록을 유지한다."""
    from app.postgres_game_workshop import TABLES

    loan = db.execute(
        """SELECT 1 FROM game.player_loans WHERE
        (source_player_id=%s OR borrower_account_id=%s)
        AND (expires_at>%s OR health_state->>'battleId' IS NOT NULL) LIMIT 1""",
        (target, target, now),
    ).fetchone()
    require(not loan, rule_codes.INVALID_STATE, "대여와 전투 정산이 종료된 뒤 삭제하세요.")
    for table in TABLES.values():
        pending = db.execute(
            f"SELECT 1 FROM game.{table} WHERE owner_player_id=%s AND claimed_at IS NULL LIMIT 1",
            (target,),
        ).fetchone()
        require(not pending, rule_codes.WORLD_WORKSHOP_PENDING,
                "공방 계약을 완료하고 결과물을 수령한 뒤 삭제하세요.", 409)

    reserved = db.execute("""
        SELECT 1 FROM game.equipment_instances
        WHERE owner_player_id=%s AND retired_at IS NULL AND reservation_id IS NOT NULL LIMIT 1""",
        (target,)).fetchone()
    require(not reserved, rule_codes.WORLD_SETTLEMENT_PENDING, "장비 예약 정산을 기다려 주세요.")


def require_deletion_settled(db, target, data, now):
    """명단 잠금 아래 마감 원본과 복구 결과를 확인한다. 단순 선택 대기는 삭제를 막지 않는다."""
    require(not data.get(world_season.BATTLE_HOLD)
            and data.get(MODE) not in (game_states.PLAYER_RESERVED, game_states.PLAYER_IN_BATTLE),
            rule_codes.WORLD_SETTLEMENT_PENDING, "전투 예약과 정산이 끝난 뒤 삭제하세요.")
    sources = set()
    pending = data.get(world_season.INHERITANCE)
    if pending:
        sources.add(pending.get(world_season.SOURCE))
    if world_season.START in data:
        try:
            closed = now >= world_season.schedule(data)["endsAt"]
        except ValueError:
            raise RuleError(rule_codes.WORLD_SETTLEMENT_PENDING, "시즌 일정을 확인하세요.") from None
        if closed:
            sources.add(data.get(world_channels.SEASON))
    for season in sources:
        snapshot = db.execute("""
            SELECT 1 FROM game.world_equipment_snapshots s
            LEFT JOIN game.world_equipment_reviews r USING(world_id,season_id,player_id)
            WHERE s.world_id=%s AND s.season_id=%s AND s.player_id=%s
              AND (NOT s.usage_under_review OR r.resolved_at IS NOT NULL)""",
            (data.get(world_channels.WORLD), season, target)).fetchone()
        require(snapshot, rule_codes.WORLD_SETTLEMENT_PENDING, "시즌 정산과 장비 사용 기록 확인을 기다려 주세요.")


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
    world = next((r for r in rows if r["id"] == target and r["season_id"] == WORLD_SLOT), None)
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
    require_settled_contracts(db, target, now)
    require_deletion_settled(db, target, data, now)
    if current == world:
        current = next((row for row in rows if row["id"] == owner), None)
        require(
            current and not current["active"] and not current["data"].get("battleId"),
            rule_codes.INVALID_STATE,
            "복귀할 기본 캐릭터를 확인하세요.",
        )
        switch_selection(db, session, current)
    db.execute("DELETE FROM game.guild_recruitments WHERE owner_player_id=%s", (target,))
    db.execute(
        """UPDATE game.players SET data=(data-'openWorldOnly'-%s::text) || %s WHERE id=%s""",
        (world_navigation.DESTINATION, Jsonb(dict(name=None, deletedAt=now)), target),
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
