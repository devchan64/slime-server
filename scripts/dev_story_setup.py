"""개발 DB 전용. 게임 계정에는 조회만, 편집기에는 대본 복제 권한만 부여한다."""
from pathlib import Path
import os
import secrets

import psycopg
from psycopg import sql

DEV_DB = dict(host="127.0.0.1", port=15433, dbname="slime_dev", connect_timeout=3)
OWNER = "slime_dev_owner"
WRITER = "slime_dev_story_writer"
API = "slime_dev_api"
SECRETS = Path(__file__).resolve().parents[1] / ".local/dev-game"
WRITER_KEY = SECRETS / "story-writer"
ENABLED = SECRETS / "story-enabled"
DDL = """
CREATE SCHEMA IF NOT EXISTS dev_story;
REVOKE ALL ON SCHEMA dev_story FROM PUBLIC;
CREATE TABLE IF NOT EXISTS dev_story.scenes (
    management_id text NOT NULL,
    scene_id text NOT NULL,
    language text NOT NULL,
    edit_version bigint NOT NULL CHECK (edit_version > 0),
    body jsonb,
    synced_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (management_id,scene_id,language)
);
"""


def setup():
    """재실행 시 기존 역할의 비밀번호를 바꾸지 않는다. 준비되지 않은 전용 DB에는 설치하지 않는다."""
    with psycopg.connect(**DEV_DB, user=OWNER, password=(SECRETS / "admin").read_text().strip()) as db:
        ready = db.execute("""SELECT to_regclass('game.worker_release_status') IS NOT NULL
                              AND to_regnamespace('content') IS NULL""").fetchone()[0]
        if not ready:
            raise RuntimeError("게임 개발 DB를 먼저 준비하세요.")
        exists = db.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (WRITER,)).fetchone()
        if not exists:
            if not WRITER_KEY.exists():
                with os.fdopen(os.open(WRITER_KEY, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "w") as f:
                    f.write(secrets.token_hex(32))
            db.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(WRITER), sql.Literal(WRITER_KEY.read_text().strip())))
        db.execute(DDL)
        for role in (API, WRITER):
            db.execute(sql.SQL("GRANT USAGE ON SCHEMA dev_story TO {}").format(sql.Identifier(role)))
            db.execute(sql.SQL("GRANT SELECT ON dev_story.scenes TO {}").format(sql.Identifier(role)))
        db.execute(sql.SQL("GRANT INSERT, UPDATE ON dev_story.scenes TO {}").format(sql.Identifier(WRITER)))
    with psycopg.connect(**DEV_DB, user=WRITER, password=WRITER_KEY.read_text().strip()) as writer:
        writer.execute("SELECT 1 FROM dev_story.scenes LIMIT 1")
    ENABLED.touch(mode=0o600)


if __name__ == "__main__":
    setup()
