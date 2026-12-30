"""worker 작업별 잠금과 트랜잭션 경계. 실패한 작업은 다음 주기에 다시 선점한다."""

from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from app import channel_jobs
from app.application.field_tick import tick_field
from app.application.parcels import expire as expire_parcels
from app.db import worker_channel_transaction
from app.postgres_game_world import SPAWN_VERSION
from app.postgres_game import FORMAT, save_player
from app.postgres_game_coop import expire as expire_party
from app.postgres_game_loan_presence import release_inactive
from app.postgres_game_messages import prune_expired_direct_messages
from app.postgres_game_retention import prune_events
from app.domain import game_states
from app.domain.player import advance_version
from app.domain.rewards import apply_currency_reward


def advance_channel(session, channel, job):
    if job.channel != channel:
        raise channel_jobs.LeaseLost("작업 채널이 다릅니다.")
    with worker_channel_transaction(session) as db:
        # 경쟁 worker가 선점 가능 여부를 확인하는 동안 채널을 잠깐 잠글 수 있다.
        # 긴 작업은 기다리지 않고 현재 선점만 반환한다.
        try:
            with db.transaction():
                db.execute("SET LOCAL lock_timeout = '250ms'")
                row = db.execute(
                    "SELECT data FROM game.channels WHERE id=%s FOR UPDATE", (channel,)
                ).fetchone()
                db.execute("SET LOCAL lock_timeout TO DEFAULT")
        except LockNotAvailable:
            row = None
        if not row:
            channel_jobs.release(db, job)
            return False
        channel_jobs.validate(db, job)
        world = row["data"]
        if (
            world.get("format") != FORMAT
            or world["status"] != game_states.CHANNEL_OPEN
            or world["version"] != job.version
        ):
            channel_jobs.complete(db, job)
            return False
        pending = db.execute(
            """SELECT c.player,c.request_id,c.result,p.data FROM game.commands c
            JOIN game.players p ON p.id=c.player AND p.data->>'pendingExploration'=c.request_id
            WHERE p.channel=%s AND p.data->>'format'=%s AND c.result->>'kind'='community_explore'
              AND c.result->>'settled'='false'
            ORDER BY c.created,c.player LIMIT 1 FOR UPDATE OF p SKIP LOCKED""",
            (channel, FORMAT),
        ).fetchone()
        if pending:
            result, state = pending["result"], pending["data"]
            if result["revision"] != state["version"]:
                raise ValueError("탐사 요청과 플레이어 상태 버전이 다릅니다.")
            state["coins"] = apply_currency_reward(state["coins"], result["reward"])
            advance_version(state)
            state["pendingExploration"] = None
            save_player(db, pending["player"], state)
            result["settled"] = True
            db.execute(
                "UPDATE game.commands SET result=%s WHERE player=%s AND request_id=%s",
                (Jsonb(result), pending["player"], pending["request_id"]),
            )
            world["version"] += 1
            db.execute("UPDATE game.channels SET data=%s WHERE id=%s", (Jsonb(world), channel))
        channel_jobs.complete(db, job)
        return bool(pending)


def tick(session, channel):
    if not session.execute(
        """SELECT 1 FROM game.players WHERE channel=%s
            AND data->>'format'=%s AND data->>'pendingExploration' IS NOT NULL LIMIT 1""",
        (channel, FORMAT),
    ).fetchone():
        return False
    job = channel_jobs.claim(channel, worker_database_session=session)
    if job is None:
        return False
    try:
        return advance_channel(session, channel, job)
    except channel_jobs.LeaseLost:
        return False


def prune_chat(db):
    """현재 서버가 관리하는 방만 잠그고 만료된 대화 본문을 삭제한다."""
    from psycopg import sql

    from app.postgres_game_combat import FORMAT as SOLO

    cutoff = channel_jobs.database_time(db) - 86400
    for table, condition, value, key in (
        ("channels", "id LIKE 'community:%%' OR data ? 'mapDefinitionId'", None, "messages"),
        ("battles", "data->>'format'=%s", SOLO, "messages"),
        ("battles", "data->>'format'=%s", SOLO, "spectatorMessages"),
    ):
        query = sql.SQL("""WITH expired AS (
            SELECT id FROM game.{table} WHERE ({condition}) AND data ? {key}
              AND EXISTS (SELECT FROM jsonb_array_elements(data->{key}) m
                          WHERE (m->>'at')::float8 <= %s)
            ORDER BY id LIMIT 100 FOR UPDATE SKIP LOCKED)
            UPDATE game.{table} r SET data=jsonb_set(data,ARRAY[{key}],coalesce((
                SELECT jsonb_agg(m ORDER BY n)
                FROM jsonb_array_elements(r.data->{key}) WITH ORDINALITY AS entries(m,n)
                WHERE (m->>'at')::float8 > %s),'[]'::jsonb))
            FROM expired e WHERE r.id=e.id""").format(
            table=sql.Identifier(table), condition=sql.SQL(condition), key=sql.Literal(key)
        )
        db.execute(query, (cutoff, cutoff) if value is None else (value, cutoff, cutoff))


def expire_rewards(db):
    db.execute(
        """WITH expired AS (
        SELECT id FROM game.account_rewards WHERE status='STORED' AND expires_at<=%s
        ORDER BY expires_at,id LIMIT 100 FOR UPDATE SKIP LOCKED)
        UPDATE game.account_rewards r SET status='EXPIRED',materials=NULL,raw_origins=NULL FROM expired e WHERE r.id=e.id""",
        (channel_jobs.database_time(db),),
    )


def prune_stream(db):
    now = channel_jobs.database_time(db)
    db.execute("DELETE FROM game.tickets WHERE expires<=%s", (now,))
    db.execute("DELETE FROM game.chat_tickets WHERE expires<=%s", (now,))
    return prune_events(db, now)


def cleanup(session, fields):
    """정리 항목마다 독립적으로 커밋한다. 실패한 묶음만 롤백된다."""
    if fields:
        from app.postgres_game_economy import refresh_prices

        with session.transaction():
            refresh_prices(session)
    with session.transaction():
        prune_chat(session)
    with session.transaction():
        release_inactive(session)
        expire_rewards(session)
        expire_parcels(session)
        prune_expired_direct_messages(session)
    with session.transaction():
        prune_stream(session)


FIELD_CHANNELS = """
    SELECT d.channel_id, d.map_definition_id, c.data -> %s::text AS spawn_version,
           EXISTS (SELECT 1 FROM game.players p WHERE p.channel=d.channel_id
                   AND p.data->>'mode'=%s AND NOT p.active)
           OR c.data @> '{"monsters":[{"soloRespawn":true}]}'::jsonb AS needs_tick
    FROM game.channel_directory d JOIN game.channels c ON c.id=d.channel_id
    ORDER BY d.channel_id
"""


def tick_active_fields(session, fields):
    """기동 첫 주기부터 비활성 필드도 검사한다. 잠금·전투로 보류한 구버전은 다음 주기에 다시 선택한다."""
    if not fields:
        return
    with session.transaction():
        expire_party(session)
    rows = session.execute(FIELD_CHANNELS, (SPAWN_VERSION, game_states.PLAYER_FIELD)).fetchall()
    for row in rows:
        field = fields.get(row["map_definition_id"])
        if not field:
            continue
        if row["needs_tick"]:
            tick_field(session, row["channel_id"], field)
        elif SPAWN_VERSION in field and (row["spawn_version"] or 0) < field[SPAWN_VERSION]:
            tick_field(session, row["channel_id"], field, refresh_only=True)
