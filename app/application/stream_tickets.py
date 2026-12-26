"""실시간 접속권 교체. 연결과 커밋은 호출자가 관리한다."""

import hashlib

from app.application.player_view import snapshot
from app.application.sessions import lock_roster


def ticket_hash(secret):
    return "field:" + hashlib.sha256(secret.encode()).hexdigest()


def issue_ticket(db, token, secret):
    session, player, _ = lock_roster(db, token)
    snapshot(db, session, player)
    db.execute(
        """DELETE FROM game.tickets WHERE (hash LIKE 'field:%%' AND player=%s)
        OR expires<=extract(epoch FROM clock_timestamp())""",
        (player["id"],),
    )
    db.execute(
        """INSERT INTO game.tickets(hash,player,generation,expires)
        VALUES (%s,%s,%s,extract(epoch FROM clock_timestamp())+30)""",
        (ticket_hash(secret), player["id"], session["generation"]),
    )
