"""공개 서버에서 확인한 접속만으로 대여 정원을 반환한다. 호출 전에 플레이어를 잠근다."""
from app.domain.player import advance_player
from app.domain.vitality import maximum_health, reached_recovery_threshold

from psycopg.types.json import Jsonb
from app.channel_jobs import database_time
from app.domain.health_precision import read_health_hundredths, write_health_hundredths
from app.domain.player_precision import read_attribute_hundredths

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
        h = row["health_state"]
        if h.get("fieldRestSettledAt") is not None:
            continue
        start = max(row["started_at"], h.get("healthLogoutAt", offline), h.get("healthBattleEndedAt", 0))
        minutes = int((now - start) // 60)
        if minutes <= 0:
            continue
        body = read_attribute_hundredths(h, "body")
        maximum = maximum_health(body)
        write_health_hundredths(h, read_health_hundredths(h) + minutes * body, maximum)
        if reached_recovery_threshold(h, maximum):
            h["healthRecoveryPending"] = False
        h.pop("healthLogoutAt", None)
        h["version"] = h.get("version", 0) + 1
        db.execute("UPDATE game.player_loans SET health_state=%s WHERE id=%s", (Jsonb(h), row["id"]))


def touch_borrower(db, player):
    data = player["data"]
    if player["active"] or (MARK not in data and not data.get("borrowedPartyLoanIds")):
        return
    now = database_time(db)
    if release_due(db, player, now):
        return
    if MARK in data and now - data[MARK] >= GRACE + 60:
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
