"""PostgreSQL 게임 DB 연결 및 공통 스키마 마이그레이션."""
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path

import psycopg
from psycopg.rows import dict_row


MIGRATIONS = ("001_player_columns.sql", "002_game.sql", "003_game_features.sql", "004_accounts.sql", "005_account_costumes.sql",
              "006_accessory_slots.sql", "007_world_season_evidence.sql", "008_world_seasons.sql", "009_world_season_awards.sql", "010_world_equipment_use.sql",
              "011_world_equipment_snapshots.sql", "012_world_season_starts.sql", "013_world_shop.sql", "014_parcel_claims.sql",
              "015_world_choice_outages.sql", "016_world_equipment_reviews.sql", "017_world_tool_use.sql", "018_world_support_rewards.sql",
              "019_city_price_additions.sql", "020_music_volume.sql")


def game_database_options():
    password = Path(os.environ["DB_PASSWORD_FILE"]).read_text(encoding="utf-8").rstrip("\r\n")
    if not password:
        raise ValueError("DB 비밀번호 파일이 비어 있습니다.")
    return dict(
        host=os.environ.get("DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("DB_PORT", "15432")),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=password,
        row_factory=dict_row,
        connect_timeout=5,
        options="-c statement_timeout=10000 -c lock_timeout=5000",
    )


def connect():
    return psycopg.connect(**game_database_options())


@contextmanager
def worker_channel_transaction(worker_database_session=None):
    """worker가 연결을 재사용해도 각 작업은 별도로 커밋한다."""
    if worker_database_session is None:
        with connect() as connection:
            yield connection
        return
    if (not worker_database_session.autocommit
            or worker_database_session.info.transaction_status != psycopg.pq.TransactionStatus.IDLE):
        raise ValueError("worker는 트랜잭션 밖의 autocommit 연결이 필요합니다.")
    with worker_database_session.transaction():
        yield worker_database_session


def apply_migrations(connection):
    """기존 게임 DB와 동일한 순서로 잠그고, 파일과 이력을 한 번에 반영한다."""
    root = Path(__file__).with_name("migrations")
    files = [(name, (root / name).read_bytes()) for name in MIGRATIONS]
    expected = [(name, sha256(data).hexdigest()) for name, data in files]
    with connection.transaction():
        for lock in (73101, 73102):
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (lock,))
        connection.execute("""
            CREATE SCHEMA IF NOT EXISTS game;
            CREATE SCHEMA IF NOT EXISTS game_meta;
            CREATE TABLE IF NOT EXISTS game_meta.migrations (
                name text PRIMARY KEY, digest text NOT NULL,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
        """)
        rows = connection.execute("SELECT name, digest FROM game_meta.migrations ORDER BY name").fetchall()
        if [(row["name"], row["digest"]) for row in rows] != expected[:len(rows)]:
            raise RuntimeError("적용된 마이그레이션과 파일 목록 또는 해시가 다릅니다.")
        for name, data in files[len(rows):]:
            connection.execute(data.decode("utf-8"))
            connection.execute("INSERT INTO game_meta.migrations(name, digest) VALUES (%s, %s)",
                               (name, sha256(data).hexdigest()))
    return len(files) - len(rows)


def migrate():
    with connect() as connection:
        return apply_migrations(connection)


if __name__ == "__main__":
    print(f"PostgreSQL 공통 마이그레이션 {migrate()}개 적용")
