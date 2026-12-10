"""자체 운영 서버의 플레이어 계정 및 만료되는 접속 토큰."""
import argparse
from contextlib import closing
import getpass
import hashlib
import hmac
from pathlib import Path
import secrets
import sqlite3
import time


def open_community_database(database_path):
    connection = sqlite3.connect(database_path, timeout=10)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def migrate_account_tables(connection):
    with connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS community_accounts (
            player_id TEXT PRIMARY KEY,
            login_name TEXT UNIQUE NOT NULL,
            password_salt BLOB NOT NULL,
            password_digest BLOB NOT NULL
        )""")
        connection.execute("""CREATE TABLE IF NOT EXISTS community_sessions (
            token_digest BLOB PRIMARY KEY,
            player_id TEXT NOT NULL REFERENCES community_accounts(player_id) ON DELETE CASCADE,
            expires_at INTEGER NOT NULL
        )""")


def derive_password_digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=64*1024*1024)


def create_player_account(connection, login_name, password):
    if not login_name.strip() or login_name != login_name.strip() or len(login_name) > 80:
        raise ValueError("로그인 이름은 앞뒤 공백 없이 1~80자로 입력하세요.")
    if not 12 <= len(password) <= 256:
        raise ValueError("비밀번호는 12~256자로 입력하세요.")
    salt = secrets.token_bytes(16)
    player_id = secrets.token_hex(16)
    with connection:
        connection.execute("INSERT INTO community_accounts VALUES (?, ?, ?, ?)",
                           (player_id, login_name, salt, derive_password_digest(password, salt)))
    return player_id


def issue_player_session(connection, login_name, password):
    if not isinstance(password, str) or len(password) > 256:
        raise PermissionError("로그인 정보를 확인하세요.")
    account = connection.execute(
        "SELECT player_id, password_salt, password_digest FROM community_accounts WHERE login_name = ?",
        (login_name,),
    ).fetchone()
    digest = derive_password_digest(password, account[1] if account else bytes(16))
    if not account or not hmac.compare_digest(digest, account[2]):
        raise PermissionError("로그인 정보를 확인하세요.")
    token = secrets.token_urlsafe(32)
    expires_in = 3600
    now = int(time.time())
    with connection:
        connection.execute("DELETE FROM community_sessions WHERE expires_at <= ?", (now,))
        connection.execute("INSERT INTO community_sessions VALUES (?, ?, ?)",
                           (hashlib.sha256(token.encode()).digest(), account[0], now + expires_in))
    return {"access_token": token, "expires_in": expires_in, "user_id": account[0]}


def authenticate_player_session(connection, token):
    session = connection.execute(
        "SELECT player_id FROM community_sessions WHERE token_digest = ? AND expires_at > ?",
        (hashlib.sha256(token.encode()).digest(), int(time.time())),
    ).fetchone()
    if session is None:
        raise PermissionError("유효한 게임 세션이 필요합니다.")
    return session[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="커뮤니티 서버 플레이어 계정을 생성합니다.")
    parser.add_argument("database", type=Path)
    parser.add_argument("login_name")
    args = parser.parse_args()
    with closing(open_community_database(args.database)) as database:
        migrate_account_tables(database)
        create_player_account(database, args.login_name, getpass.getpass("비밀번호: "))
