"""채널 작업을 선점하고 플레이어 보상과 영수증을 함께 커밋한다."""

import signal
from threading import Event
from time import monotonic

from app.application.worker_jobs import advance_channel as advance_channel
from app.application.worker_jobs import cleanup as cleanup
from app.application.worker_jobs import expire_rewards as expire_rewards
from app.application.worker_jobs import prune_chat as prune_chat
from app.application.worker_jobs import prune_stream as prune_stream
from app.application.worker_jobs import tick as tick
from app.application.worker_jobs import tick_active_fields as tick_active_fields
from app.db import connect
from app.postgres_game import channel_id, load_world
from app.postgres_game_auto import tick_auto
from app.application import season_battles, season_points, season_start
from app.runtime_fields import runtime_fields
from app.worker_release_status import record_worker_release_status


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
                cleanup(session, fields)
                season_points.tick(session)
                season_start.tick(session, fields)
                next_cleanup = monotonic() + 60
            if monotonic() >= next_report:
                record_worker_release_status(session)
                next_report = monotonic() + 2
                tick_active_fields(session, fields)
            if fields:
                season_battles.tick(session, fields)
                tick_auto(session, fields)
            if not tick(session, channel):
                stop.wait(0.5)


if __name__ == "__main__":
    run()
