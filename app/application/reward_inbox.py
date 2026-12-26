"""계정 보관 보상 조회. 연결과 커밋은 호출자가 관리한다."""

from app import rule_codes
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.postgres_game_inventory import catalog
from app.rule_errors import require


def rewards(db, after, token):
    session, _, _ = lock_roster(db, token)
    owner = session["user_id"]
    now = database_time(db)
    lower = (0, "")
    if after:
        cursor = db.execute(
            "SELECT stored_at FROM game.account_rewards WHERE owner_id=%s AND id=%s", (owner, str(after))
        ).fetchone()
        require(cursor, rule_codes.ACCOUNT_REWARD_NOT_FOUND, "보상을 찾을 수 없습니다.", 404)
        lower = (cursor["stored_at"], str(after))
    rows = db.execute(
        """SELECT id,materials,stored_at,expires_at FROM game.account_rewards
        WHERE owner_id=%s AND status='STORED' AND expires_at>%s AND (stored_at,id)>(%s,%s)
        ORDER BY stored_at,id LIMIT 101""",
        (owner, now, *lower),
    ).fetchall()
    entries = []
    for row in rows[:100]:
        for item in row["materials"]:
            key = item["materialId"]
            spec = catalog()["materials"].get(key, {})
            item["nameTranslations"] = dict(ko=spec.get("name", key), en=spec.get("englishName", key))
        entries.append(
            dict(
                id=row["id"],
                storedAt=row["stored_at"],
                expiresAt=row["expires_at"],
                materials=row["materials"],
            )
        )
    return dict(serverTime=now, entries=entries, nextCursor=rows[99]["id"] if len(rows) > 100 else None)
