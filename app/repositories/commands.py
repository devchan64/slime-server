"""플레이어 잠금을 보유한 호출자의 트랜잭션에서만 영수증을 읽고 기록한다."""

from psycopg.types.json import Jsonb


def find(db, player_id, request_id, *, include_hunt=False):
    """대리 사냥 영수증은 일반 명령 보관 기간이 지나도 입장 명령에서 조회한다."""
    if include_hunt:
        return db.execute(
            """SELECT hash,result FROM game.commands WHERE player=%s AND request_id=%s
            UNION ALL SELECT hash,result FROM game.substitute_hunt_receipts
            WHERE player=%s AND request_id=%s LIMIT 1""",
            (player_id, request_id, player_id, request_id),
        ).fetchone()
    return db.execute(
        "SELECT hash,result FROM game.commands WHERE player=%s AND request_id=%s",
        (player_id, request_id),
    ).fetchone()


def record_command(db, player_id, request_id, digest, result, now):
    db.execute(
        "INSERT INTO game.commands(player,request_id,hash,result,created) VALUES (%s,%s,%s,%s,%s)",
        (player_id, request_id, digest, Jsonb(result), now),
    )
