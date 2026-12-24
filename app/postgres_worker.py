"""채널 작업을 선점하고 플레이어 보상과 영수증을 함께 커밋한다."""
import signal
from time import monotonic
from threading import Event

from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from app import channel_jobs
from app.postgres_game_auto import tick_auto
from app.postgres_game_coop import expire as expire_party
from app.postgres_game_parcels import expire as expire_parcels
from app.postgres_game_retention import prune_events
from app.postgres_game_messages import prune_expired_direct_messages
from app.postgres_game_loan_presence import release_inactive
from app.postgres_game_field import runtime_fields, tick_field
from app.worker_release_status import record_worker_release_status
from app.db import connect, worker_channel_transaction
from app.postgres_game import FORMAT, channel_id, load_world, save_player
from slime_core.rewards import apply_currency_reward


def advance_channel(session, channel, job):
    if job.channel != channel:
        raise channel_jobs.LeaseLost("작업 채널이 다릅니다.")
    with worker_channel_transaction(session) as db:
        # 경쟁 worker가 선점 가능 여부를 확인하는 동안 채널을 잠깐 잠글 수 있다.
        # 긴 작업은 기다리지 않고 현재 선점만 반환한다.
        try:
            with db.transaction():
                db.execute("SET LOCAL lock_timeout = '250ms'")
                row = db.execute("SELECT data FROM game.channels WHERE id=%s FOR UPDATE",
                                 (channel,)).fetchone()
                db.execute("SET LOCAL lock_timeout TO DEFAULT")
        except LockNotAvailable:
            row = None
        if not row:
            channel_jobs.release(db, job)
            return False
        channel_jobs.validate(db, job)
        world = row["data"]
        if world.get("format") != FORMAT or world["status"] != "OPEN" or world["version"] != job.version:
            channel_jobs.complete(db, job)
            return False
        pending = db.execute("""SELECT c.player,c.request_id,c.result,p.data FROM game.commands c
            JOIN game.players p ON p.id=c.player AND p.data->>'pendingExploration'=c.request_id
            WHERE p.channel=%s AND p.data->>'format'=%s AND c.result->>'kind'='community_explore'
              AND c.result->>'settled'='false'
            ORDER BY c.created,c.player LIMIT 1 FOR UPDATE OF p SKIP LOCKED""", (channel, FORMAT)).fetchone()
        if pending:
            result, state = pending["result"], pending["data"]
            if result["revision"] != state["version"]:
                raise ValueError("탐사 요청과 플레이어 상태 버전이 다릅니다.")
            state["coins"] = apply_currency_reward(state["coins"], result["reward"])
            state["version"] += 1
            state["pendingExploration"] = None
            save_player(db, pending["player"], state)
            result["settled"] = True
            db.execute("UPDATE game.commands SET result=%s WHERE player=%s AND request_id=%s",
                       (Jsonb(result), pending["player"], pending["request_id"]))
            world["version"] += 1
            db.execute("UPDATE game.channels SET data=%s WHERE id=%s", (Jsonb(world), channel))
        channel_jobs.complete(db, job)
        return bool(pending)


def tick(session, channel):
    if not session.execute("""SELECT 1 FROM game.players WHERE channel=%s
            AND data->>'format'=%s AND data->>'pendingExploration' IS NOT NULL LIMIT 1""",
            (channel, FORMAT)).fetchone():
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
            FROM expired e WHERE r.id=e.id""").format(table=sql.Identifier(table),condition=sql.SQL(condition), key=sql.Literal(key))
        db.execute(query, (cutoff, cutoff) if value is None else (value, cutoff, cutoff))


def expire_rewards(db):
    db.execute("""WITH expired AS (
        SELECT id FROM game.account_rewards WHERE status='STORED' AND expires_at<=%s
        ORDER BY expires_at,id LIMIT 100 FOR UPDATE SKIP LOCKED)
        UPDATE game.account_rewards r SET status='EXPIRED',materials=NULL FROM expired e WHERE r.id=e.id""",
        (channel_jobs.database_time(db),))


def prune_stream(db):
    now = channel_jobs.database_time(db)
    db.execute("DELETE FROM game.tickets WHERE expires<=%s", (now,))
    db.execute("DELETE FROM game.chat_tickets WHERE expires<=%s", (now,))
    return prune_events(db, now)


def run():
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    channel = channel_id(load_world())
    fields = runtime_fields()
    with connect() as session:
        session.autocommit = True
        next_report = next_cleanup = 0
        while not stop.is_set():
            if monotonic() >= next_cleanup:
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
                next_cleanup = monotonic() + 60
            if monotonic() >= next_report:
                record_worker_release_status(session)
                next_report = monotonic() + 2
                if fields:
                    with session.transaction():
                        expire_party(session)
                    rows = session.execute("""SELECT d.channel_id,d.map_definition_id FROM game.channel_directory d
                        WHERE EXISTS (SELECT 1 FROM game.players p WHERE p.channel=d.channel_id
                            AND p.data->>'mode'='FIELD' AND NOT p.active)
                           OR EXISTS (SELECT 1 FROM game.channels c WHERE c.id=d.channel_id
                               AND c.data @> '{"monsters":[{"soloRespawn":true}]}'::jsonb)
                        ORDER BY d.channel_id""").fetchall()
                    for row in rows:
                        field = fields.get(row["map_definition_id"])
                        if field:
                            tick_field(session, row["channel_id"], field)
            if fields:
                tick_auto(session, fields)
            if not tick(session, channel):
                stop.wait(0.5)


if __name__ == "__main__":
    run()
