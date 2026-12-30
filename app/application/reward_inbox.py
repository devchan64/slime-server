"""계정 보관 보상 조회. 연결과 커밋은 호출자가 관리한다."""

from psycopg.types.json import Jsonb

from app import rule_codes
from app.application.world_access import require_current_world
from app.domain import story_regions, world_channels
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.postgres_game_inventory import catalog
from app.rule_errors import require


def reward_scope(player):
    """미분류된 기존 지원 물품은 스토리에서만 조회·수령한다."""
    data = player["data"]
    if not data.get(story_regions.OPEN_WORLD):
        return {}
    require_current_world(player)
    return world_channels.scope(data)


def rewards(db, after, token):
    session, player, _ = lock_roster(db, token)
    scope = Jsonb(reward_scope(player))
    owner = session["user_id"]
    now = database_time(db)
    lower = (0, "")
    if after:
        cursor = db.execute(
            "SELECT stored_at FROM game.account_rewards WHERE owner_id=%s AND id=%s AND reward_scope=%s", (owner, str(after), scope)
        ).fetchone()
        require(cursor, rule_codes.ACCOUNT_REWARD_NOT_FOUND, "보상을 찾을 수 없습니다.", 404)
        lower = (cursor["stored_at"], str(after))
    rows = db.execute(
        """SELECT id,materials,stored_at,expires_at FROM game.account_rewards
        WHERE owner_id=%s AND reward_scope=%s AND status='STORED' AND expires_at>%s AND (stored_at,id)>(%s,%s)
        ORDER BY stored_at,id LIMIT 101""",
        (owner, scope, now, *lower),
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
