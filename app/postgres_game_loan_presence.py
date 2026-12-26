"""공개 서버에서 확인한 접속만으로 대여 정원을 반환한다. 호출 전에 플레이어를 잠근다."""
from app.domain.player import VERSION, advance_player
from app.domain.vitality import SETTLED_AT, recover_offline_health

from psycopg.types.json import Jsonb
from app.channel_jobs import database_time
from slime_engine.recovery import SECONDS_PER_MINUTE, recovery_window

HEALTH_STATE = "health_state"
LOAN_STARTED_AT = "started_at"
LOGOUT_AT = "healthLogoutAt"
BATTLE_ENDED_AT = "healthBattleEndedAt"
LOAN_ID = "id"

OFFLINE_SECONDS = 86400
GRACE = 30
MARK = "communityLoanSeenAt"


def release_due(db, player, now):
    data = player["data"]
    seen = data.get(MARK)
    if seen is None or now < seen + GRACE + OFFLINE_SECONDS:
        return False
    deadline = seen + GRACE + OFFLINE_SECONDS
    # 전투 중인 계약도 새 대여 정원에서 제외하되 전투에 고정된 사본은 끝까지 정산한다.
    rows = db.execute(
        """SELECT id,expires_at FROM game.player_loans
        WHERE borrower_account_id=%s AND started_at<%s AND expires_at>%s
        ORDER BY id FOR UPDATE""",
        (player["id"], deadline, deadline),
    ).fetchall()
    for loan in rows:
        db.execute(
            """INSERT INTO game.party_loan_releases
            (loan_id,borrower_account_id,original_expires_at,released_at,processed_at,reason)
            VALUES (%s,%s,%s,%s,%s,'LEADER_OFFLINE')""",
            (loan["id"], player["id"], loan["expires_at"], deadline, now),
        )
        db.execute("UPDATE game.player_loans SET expires_at=%s WHERE id=%s", (deadline, loan["id"]))
    data.pop(MARK)
    if rows or data.get("borrowedPartyLoanIds"):
        data.update(
            borrowedPartyLoanIds=[],
            lastPartyDisband=dict(
                reason="LEADER_OFFLINE", at=deadline, processedAt=now, leaderId=player["id"], partyId=None
            ),
        )
        advance_player(player)
    db.execute(
        "UPDATE game.players SET data=%s,head=%s WHERE id=%s", (Jsonb(data), player["head"], player["id"])
    )
    return True


def recover_loans(db, pid, offline, now):
    rows = db.execute(
        """SELECT id,started_at,health_state FROM game.player_loans
        WHERE borrower_account_id=%s AND expires_at>%s AND health_state IS NOT NULL
        AND health_state->>'battleId' IS NULL ORDER BY id FOR UPDATE""",
        (pid, now),
    ).fetchall()
    for row in rows:
        health = row[HEALTH_STATE]
        if health.get(SETTLED_AT) is not None:
            continue
        start = max(row[LOAN_STARTED_AT], health.get(LOGOUT_AT, offline), health.get(BATTLE_ENDED_AT, 0))
        minutes = recovery_window(start, now).minutes
        if not minutes:
            continue
        recover_offline_health(health, minutes)
        health.pop(LOGOUT_AT, None)
        health[VERSION] = health.get(VERSION, 0) + 1
        db.execute("UPDATE game.player_loans SET health_state=%s WHERE id=%s", (Jsonb(health), row[LOAN_ID]))


def touch_borrower(db, player):
    data = player["data"]
    if player["active"] or (MARK not in data and not data.get("borrowedPartyLoanIds")):
        return
    now = database_time(db)
    if release_due(db, player, now):
        return
    if MARK in data and now - data[MARK] >= GRACE + SECONDS_PER_MINUTE:
        recover_loans(db, player["id"], data[MARK] + GRACE, now)
    if MARK not in data or now - data[MARK] >= 5:
        data[MARK] = now
        db.execute(
            "UPDATE game.players SET data=jsonb_set(data,'{communityLoanSeenAt}',%s) WHERE id=%s",
            (Jsonb(now), player["id"]),
        )


def release_inactive(db):
    now = database_time(db)
    rows = db.execute(
        """SELECT id,data,head FROM game.players WHERE NOT active
        AND data ? 'communityLoanSeenAt' AND (data->>'communityLoanSeenAt')::float8<=%s
        ORDER BY id LIMIT 100 FOR UPDATE SKIP LOCKED""",
        (now - GRACE - OFFLINE_SECONDS,),
    ).fetchall()
    return sum(release_due(db, row, now) for row in rows)
