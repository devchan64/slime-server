"""소포 도착과 보관함 조회. 연결과 커밋은 호출자가 관리한다."""

from app import rule_codes
from app.application import parcel_rights
from app.account_ownership import account_owner
from app.application.parcels import label
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.longsword_identifiers import project_longsword_identifiers
from app.postgres_game_achievements import project_retired_attachments
from app.rule_errors import require


def notice(db, token):
    _, player, _ = lock_roster(db, token)
    now = database_time(db)
    row = db.execute(
        """SELECT count(*) AS n FROM game.system_parcels WHERE owner_id=%s
        AND status='STORED' AND expires_at>%s""",
        (account_owner(db, player["id"]), now),
    ).fetchone()
    return dict(playerId=player["id"], pendingCount=row["n"], serverTime=now)


def mailbox(db, token, after, includeNames):
    _, player, _ = lock_roster(db, token)
    owner, now = account_owner(db, player["id"]), database_time(db)
    lower = (float("-inf"), "")
    if after:
        cursor = db.execute(
            "SELECT sent_at FROM game.system_parcels WHERE owner_id=%s AND id=%s", (owner, str(after))
        ).fetchone()
        require(cursor, rule_codes.NOT_FOUND, "소포 목록 기준을 확인하세요.", 404)
        lower = cursor["sent_at"], str(after)
    rows = db.execute(
        """SELECT id,player_id,attachment_scopes,attachments,sent_at,expires_at FROM game.system_parcels
        WHERE owner_id=%s AND status='STORED' AND expires_at>%s AND (sent_at,id)>(%s,%s)
        ORDER BY sent_at,id LIMIT 101""",
        (owner, now, *lower),
    ).fetchall()
    entries = []
    for row in rows[:100]:
        items = project_retired_attachments(project_longsword_identifiers(row["attachments"]))
        entry = dict(
            parcelId=row["id"], attachments=items, sentAt=row["sent_at"], expiresAt=row["expires_at"]
        )
        if parcel_rights.scoped(db, row):
            entry["attachmentStates"] = parcel_rights.statuses(db, row, player, now)
        if includeNames:
            entry["attachmentNames"] = [label(item) for item in items]
        entries.append(entry)
    return dict(
        serverTime=now,
        playerVersion=player["data"]["version"],
        entries=entries,
        nextCursor=rows[99]["id"] if len(rows) > 100 else None,
    )
