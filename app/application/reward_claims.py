"""계정 보상 수령과 가방 저장을 같은 잠금 안에서 처리한다."""

from collections import Counter

from app import rule_codes
from app.domain import raw_stock
from app.application.party import save_player
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.db import connect
from app.rule_errors import require
from app.domain import game_states


def claim(token, rid=None):
    with connect() as db:
        session, p, _ = lock_roster(db, token)
        require(not p["active"], rule_codes.PLAYER_BUSY, "기존 세션을 종료하세요.")
        owner = session["user_id"]
        now = database_time(db)
        if rid:
            rows = db.execute(
                "SELECT * FROM game.account_rewards WHERE id=%s AND owner_id=%s FOR UPDATE", (rid, owner)
            ).fetchall()
            require(rows, rule_codes.ACCOUNT_REWARD_NOT_FOUND, "보상을 찾을 수 없습니다.", 404)
            row = rows[0]
            if row["status"] == game_states.REWARD_CLAIMED:
                return dict(id=rid, status=game_states.REWARD_CLAIMED, claimedAt=row["claimed_at"])
            require(
                row["status"] == game_states.REWARD_STORED and row["expires_at"] > now,
                rule_codes.ACCOUNT_REWARD_EXPIRED,
                "보관 기한이 지났습니다.",
            )
        else:
            rows = db.execute(
                """SELECT * FROM game.account_rewards WHERE owner_id=%s AND status='STORED'
                AND expires_at>%s ORDER BY id FOR UPDATE""",
                (owner, now),
            ).fetchall()
        totals = Counter()
        for row in rows:
            for item in row["materials"]:
                totals[item["materialId"]] += item["quantity"]
        if rows:
            for row in rows:
                for item in row["materials"]:
                    raw_stock.credit(p["data"], item["materialId"], item["quantity"], raw_stock.SUPPORT, row["id"])
            db.execute(
                "UPDATE game.account_rewards SET status='CLAIMED',materials=NULL,claimed_at=%s WHERE id=ANY(%s)",
                (now, [r["id"] for r in rows]),
            )
            save_player(db, p)
        if rid:
            return dict(id=rid, status=game_states.REWARD_CLAIMED, claimedAt=now)
        return dict(
            claimedCount=len(rows),
            materials=[dict(materialId=k, quantity=v) for k, v in sorted(totals.items())],
        )
