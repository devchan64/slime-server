"""커뮤니티 월드의 미정산 탐사를 트랜잭션 단위로 처리한다."""
from contextlib import closing
import os
import signal
from threading import Event

from app.community_accounts import open_community_database, migrate_account_tables
from app.community_world import migrate_world_tables, settle_next_exploration


def run():
    stopping = Event()
    for shutdown_signal in (signal.SIGTERM, signal.SIGINT):
        signal.signal(shutdown_signal, lambda *_: stopping.set())
    with closing(open_community_database(os.environ["SLIME_DATABASE_PATH"])) as database:
        migrate_account_tables(database)
        migrate_world_tables(database)
        while not stopping.is_set():
            if not settle_next_exploration(database):
                stopping.wait(0.5)


if __name__ == "__main__":
    run()
