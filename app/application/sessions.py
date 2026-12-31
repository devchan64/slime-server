"""계정 세션과 소유 캐릭터를 잠근다. 선택 변경 시 모든 세션 세대를 함께 전진시킨다."""

from app import rule_codes
from app.application import account_field_points
from app.postgres_accounts import authenticate
from app.postgres_game_loan_presence import touch_borrower
from app.rule_errors import require


def lock_session(db, token):
    """잠금 대기 중 세션이 교체될 수 있어 계정과 세션을 잠근 후 다시 인증한다."""
    session = authenticate(db, token)
    owner = session["user_id"]
    db.execute("SELECT account_id FROM game_auth.accounts WHERE account_id=%s FOR UPDATE", (owner,))
    db.execute("SELECT account_id FROM game_auth.sessions WHERE account_id=%s FOR UPDATE", (owner,))
    return authenticate(db, token)


def lock_roster(db, token):
    return selected_roster(db, lock_session(db, token))


def selected_roster(db, session):
    """소유 캐릭터를 ID 순으로 잠근 뒤 선택된 캐릭터의 대여 접속 기록을 갱신한다."""
    owner = session["user_id"]
    rows = db.execute(
        """
        SELECT p.id,p.data,p.channel,p.epoch,p.head,p.active,p.seen,s.season_id,s.selected,a.open_world_player_id
        FROM game.cognito_players a
        JOIN game.players p ON p.id=a.player_id OR p.id IN
            (SELECT player_id FROM game.story_characters WHERE owner_id=a.player_id)
        LEFT JOIN game.story_characters s ON s.player_id=p.id
        WHERE a.player_id=%s AND (s.owner_id IS NULL OR s.owner_id=a.player_id)
          AND NOT EXISTS (SELECT 1 FROM game.cognito_players b
                          WHERE b.player_id=p.id AND b.player_id<>a.player_id)
        ORDER BY p.id FOR UPDATE OF p""",
        (owner,),
    ).fetchall()
    current = next((r for r in rows if r["selected"]), None)
    if current is None:
        current = next((r for r in rows if r["id"] == owner), None)
    characters = []
    for row in rows:
        data = row["data"]
        if not isinstance(data, dict) or not data.get("name"):
            continue
        season = data.get("achievementSeasonId")
        if not isinstance(season, str) or not season:
            continue
        if data.get("openWorldOnly"):
            if row["open_world_player_id"] != row["id"] or row["season_id"] != "@world":
                continue
        elif row["season_id"] not in (None, season) or season.startswith("@"):
            continue
        characters.append(row)
    require(current in characters, rule_codes.PLAYER_REQUIRED, "현재 선택된 기존 플레이어가 필요합니다.")
    account_field_points.bind_account(db, owner, current, characters)
    touch_borrower(db, current)
    return session, current, characters


def live_session(db, pid, generation):
    session = db.execute(
        """SELECT a.account_id AS user_id,a.generation FROM game_auth.accounts a
        JOIN game_auth.sessions s USING(account_id,generation)
        LEFT JOIN game.story_characters r ON r.owner_id=a.account_id AND r.selected
        WHERE coalesce(r.player_id,a.account_id)=%s AND a.generation=%s AND a.enabled
          AND s.expires_at>clock_timestamp() FOR SHARE OF a,s""",
        (pid, generation),
    ).fetchone()
    require(session, rule_codes.SESSION_EXPIRED, "다시 로그인하세요.", 401)
    return session


def switch_selection(db, session, target):
    owner = session["user_id"]
    db.execute("UPDATE game.story_characters SET selected=false WHERE owner_id=%s AND selected", (owner,))
    if target["season_id"] is not None:
        changed = db.execute(
            """UPDATE game.story_characters SET selected=true
            WHERE owner_id=%s AND player_id=%s""",
            (owner, target["id"]),
        )
        require(changed.rowcount == 1, rule_codes.PLAYER_REQUIRED, "캐릭터 등록을 확인하세요.")
    db.execute("UPDATE game_auth.accounts SET generation=generation+1 WHERE account_id=%s", (owner,))
    db.execute("UPDATE game_auth.sessions SET generation=generation+1 WHERE account_id=%s", (owner,))
    session["generation"] += 1


def account_music_volume(db, token: str, volume: int | None = None):
    """선택 캐릭터와 무관하게 인증한 계정의 음량을 읽거나 변경한다."""
    owner = lock_session(db, token)["user_id"]
    if volume is None:
        return db.execute(
            "SELECT music_volume AS volume FROM game.cognito_players WHERE player_id=%s", (owner,)
        ).fetchone()
    return db.execute(
        "UPDATE game.cognito_players SET music_volume=%s WHERE player_id=%s RETURNING music_volume AS volume",
        (volume, owner),
    ).fetchone()
