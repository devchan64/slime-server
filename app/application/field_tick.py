"""채널 임대를 검증한 뒤 한 트랜잭션 안에서 회복·재생성·배회를 처리한다."""

from psycopg.types.json import Jsonb

from app import channel_jobs
from app.application.battle_turn import recover_defeated, respawn
from app.db import worker_channel_transaction
from app.field_movement import roam
from app.postgres_game_world import refresh_spawn_version
from app.domain import game_states


def tick_field(session, channel, field):
    job = channel_jobs.claim(channel, worker_database_session=session)
    if not job:
        return False
    try:
        with worker_channel_transaction(session) as db:
            row = db.execute(
                """SELECT c.data FROM game.channels c JOIN game.channel_directory d ON d.channel_id=c.id
                WHERE c.id=%s AND c.data->>'mapDefinitionId'=d.map_definition_id AND d.map_definition_id=%s
                FOR UPDATE OF c SKIP LOCKED""",
                (channel, field["name"]),
            ).fetchone()
            if not row:
                channel_jobs.release(db, job)
                return False
            channel_jobs.validate(db, job)
            world = row["data"]
            changed = False
            if world.get("status") == game_states.CHANNEL_OPEN and world["version"] == job.version:
                now = channel_jobs.database_time(db)
                changed = recover_defeated(db, channel, now)
                changed = refresh_spawn_version(world, field, now) or changed
                changed = respawn(world, field, now) or changed
                changed = roam(world, field, now) or changed
            if changed:
                world["version"] += 1
                db.execute("UPDATE game.channels SET data=%s WHERE id=%s", (Jsonb(world), channel))
            channel_jobs.complete(db, job)
            return changed
    except channel_jobs.LeaseLost:
        return False
