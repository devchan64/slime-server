"""채널 임대를 검증한 뒤 한 트랜잭션 안에서 회복·재생성·배회를 처리한다."""
from app import world_fields, world_tracks
from app.domain import world_channels

from psycopg.types.json import Jsonb

from app import channel_jobs
from app.application.battle_turn import recover_defeated, respawn
from app.db import worker_channel_transaction
from app.postgres_game_world import SPAWN_VERSION, refresh_spawn_version
from app.domain import game_states


PENDING_BATTLE = """
    SELECT 1 FROM game.battles WHERE channel=%s AND data->>'status' IN (%s, %s) LIMIT 1
"""


def refresh_channel_spawn(db, channel, world, field, now):
    """채널 잠금 후 버전을 재확인하고 협동 준비·진행 중 전투와 연결된 편성을 보존한다."""
    if world.get(SPAWN_VERSION, 0) >= field.get(SPAWN_VERSION, 0):
        return False
    states = (game_states.BATTLE_PREPARING, game_states.BATTLE_ACTIVE)
    if db.execute(PENDING_BATTLE, (channel, *states)).fetchone():
        return False
    return refresh_spawn_version(world, field, now)


def tick_field(session, channel, field, *, refresh_only=False):
    """비활성 채널의 배치 교체는 플레이어 회복이나 몬스터 이동을 진행하지 않는다."""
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
            if channel.startswith(world_channels.PREFIX):
                field = field.get(world_fields.VARIANT, field)
            changed = False
            if world.get("status") == game_states.CHANNEL_OPEN and world["version"] == job.version:
                now = channel_jobs.database_time(db)
                if not refresh_only:
                    changed = recover_defeated(db, channel, now, field)
                changed = refresh_channel_spawn(db, channel, world, field, now) or changed
                if not refresh_only:
                    changed = respawn(world, field, now) or changed
                    changed = world_tracks.advance(world, field, now) or changed
            if changed:
                world["version"] += 1
                db.execute("UPDATE game.channels SET data=%s WHERE id=%s", (Jsonb(world), channel))
            channel_jobs.complete(db, job)
            return changed
    except channel_jobs.LeaseLost:
        return False
