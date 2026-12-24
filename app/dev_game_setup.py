"""Initialize only the isolated local development database."""
import os
from pathlib import Path
import secrets

from psycopg import sql

from app.db import apply_migrations, connect
from app.game_roles import grant_game_roles
from app.postgres_game_world import initialize, load_worlds


def setup():
    folder = Path(".local/dev-game")
    worlds = load_worlds()
    with connect() as db:
        if (db.info.host, db.info.dbname, db.info.user) != ("127.0.0.1", "slime_dev", "slime_dev_owner"):
            raise ValueError("전용 개발 DB 연결을 확인하세요.")
        applied = apply_migrations(db)
        for service in ("api", "worker"):
            role = "slime_dev_" + service
            path = folder / service
            exists = db.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone()
            if not path.exists() and not exists:
                with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
                    out.write(secrets.token_hex(32))
            password = path.read_text().strip()
            if not password:
                raise ValueError("개발 DB 역할의 비밀번호 파일을 확인하세요.")
            if not exists:
                db.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)))
        grant_game_roles(db, "slime_dev_api", "slime_dev_worker")
        created = initialize(db, worlds)
    print(f"마이그레이션 {applied}개 적용, 채널 {created}개 생성")


if __name__ == "__main__":
    setup()
