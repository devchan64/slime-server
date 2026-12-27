"""채널 입장과 리젠에 같은 접속·자리 예약 기준을 사용한다."""
from app import rule_codes
from app.domain import game_states
import os

from app.rule_errors import require

CAPACITY = int(os.environ.get("SLIME_CHANNEL_CAPACITY", "100"))
MAX_MULTIPLIER = int(os.environ.get("SLIME_RESPAWN_MULTIPLIER", "1"))
if CAPACITY < 1 or MAX_MULTIPLIER < 1:
    raise ValueError("채널 정원과 최대 리젠 배율은 양의 정수여야 합니다.")


def channels(db, now, channel=None):
    rows = db.execute("""
        WITH presence AS (
            SELECT channel, data->>'battleId' IS NOT NULL AS fighting,
                   data->>'mode' != %s AND seen > %s AND seen <= %s
                   AND coalesce((data->>'lastUserActivityAt')::float8, seen) > %s AS online
            FROM game.players
            WHERE (%s::text IS NULL OR channel=%s)
        )
        SELECT c.id,d.address,d.map_definition_id,c.data->>'status' AS status,
               count(*) FILTER (WHERE p.online) AS online,
               count(*) FILTER (WHERE p.online OR p.fighting) AS reserved
        FROM game.channels c JOIN game.channel_directory d ON c.id=d.channel_id
        LEFT JOIN presence p ON p.channel=c.id
        WHERE c.data->>'mapDefinitionId'=d.map_definition_id AND (%s::text IS NULL OR c.id=%s)
        GROUP BY c.id,d.address,d.map_definition_id ORDER BY c.id""",
        (game_states.PLAYER_LOBBY, now-30, now, now-300, channel, channel, channel, channel)).fetchall()
    return [dict(id=r["id"],address=r["address"],mapDefinitionId=r["map_definition_id"],status=r["status"],
                 onlineUsers=r["online"],reservedSeats=r["reserved"],capacity=CAPACITY) for r in rows]


def check_seat(db, channel, now):
    rows = channels(db, now, channel)
    require(rows and rows[0]["reservedSeats"] < CAPACITY, rule_codes.CHANNEL_FULL, "채널 정원이 찼습니다.")


def respawn_delay(db, channel, seconds, now):
    if MAX_MULTIPLIER == 1 or CAPACITY == 1:
        return seconds
    count = channels(db, now, channel)[0]["onlineUsers"]
    ratio = (min(CAPACITY, max(1, count)) - 1) / (CAPACITY - 1)
    return seconds / (1 + (MAX_MULTIPLIER - 1) * ratio)
