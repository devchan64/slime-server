"""자체 운영 계정 발급과 PostgreSQL 세션. 게임 상태는 월드 진입 시 생성한다."""
from app import rule_codes
import argparse
import getpass
import hashlib
import hmac
import secrets
from uuid import uuid4

from psycopg import sql

from app.account_ownership import account_owner
from app.community_accounts import derive_password_digest
from app.db import connect
from app.rule_errors import require


def create_account(db, login_name, password, *, existing=None):
    if not login_name.strip() or login_name != login_name.strip() or len(login_name) > 80 or "\0" in login_name:
        raise ValueError("로그인 이름은 앞뒤 공백 없이 1~80자로 입력하세요.")
    if not 12 <= len(password) <= 256:
        raise ValueError("비밀번호는 12~256자로 입력하세요.")
    salt = secrets.token_bytes(16)
    digest = derive_password_digest(password, salt)
    account = uuid4().hex
    with db.transaction():
        if existing is None:
            db.execute("""INSERT INTO game.cognito_players(issuer,subject,player_id)
                          VALUES ('urn:slime:community',%s,%s)""", (uuid4(), account))
        else:
            row = db.execute("""SELECT player_id FROM game.cognito_players
                WHERE issuer=%s AND subject=%s AND player_id=%s
                  AND issuer <> 'urn:slime:community' FOR UPDATE""", existing).fetchone()
            if not row:
                raise ValueError("기존 계정 정보가 일치하지 않습니다.")
            account = row["player_id"]
        db.execute("""INSERT INTO game_auth.accounts(account_id,login_name,password_salt,password_digest)
                      VALUES (%s,%s,%s,%s)""", (account, login_name, salt, digest))
    return account


def issue_session(db, login_name, password):
    denied = ("UNAUTHENTICATED", "로그인 정보를 확인하세요.", 401)
    require(0 < len(login_name) <= 80 and "\0" not in login_name and 0 < len(password) <= 256, *denied)
    with db.transaction():
        row = db.execute("""SELECT account_id,password_salt,password_digest,enabled
                            FROM game_auth.accounts WHERE login_name=%s""", (login_name,)).fetchone()
        digest = derive_password_digest(password, row["password_salt"] if row else bytes(16))
        require(row and hmac.compare_digest(digest, row["password_digest"]) and row["enabled"], *denied)
        account = row["account_id"]
        updated = db.execute("""UPDATE game_auth.accounts SET generation=generation+1
            WHERE account_id=%s AND enabled AND password_digest=%s RETURNING generation""",
            (account, digest)).fetchone()
        require(updated, *denied)
        token = secrets.token_urlsafe(32)
        db.execute("""INSERT INTO game_auth.sessions(account_id,token_digest,generation,expires_at)
            VALUES (%s,%s,%s,clock_timestamp()+interval '1 hour')
            ON CONFLICT (account_id) DO UPDATE SET token_digest=excluded.token_digest,
                generation=excluded.generation,expires_at=excluded.expires_at""",
            (account, hashlib.sha256(token.encode()).digest(), updated["generation"]))
    return {"access_token": token, "expires_in": 3600, "user_id": account}


def authenticate(db, token):
    row = db.execute("""SELECT a.account_id AS user_id, a.generation
        FROM game_auth.accounts a JOIN game_auth.sessions s USING(account_id,generation)
        WHERE s.token_digest=%s AND a.enabled AND s.expires_at>clock_timestamp()""",
        (hashlib.sha256(token.encode()).digest(),)).fetchone()
    require(row, rule_codes.SESSION_EXPIRED, "다시 로그인하세요.", 401)
    return row


def require_player(db, token, player_id=None):
    """게임 작업과 같은 트랜잭션에서 현재 선택된 본인 플레이어만 허용한다."""
    session = authenticate(db, token)
    owner = session["user_id"]
    if player_id is None:
        player_id = owner
    selected = db.execute("""SELECT player_id FROM game.story_characters
                             WHERE owner_id=%s AND selected""", (owner,)).fetchone()
    expected = selected["player_id"] if selected else owner
    require(player_id == expected and account_owner(db, player_id) == owner,
            rule_codes.FORBIDDEN, "선택된 본인 플레이어가 필요합니다.", 403)
    return session


def logout(db, token):
    result = db.execute("DELETE FROM game_auth.sessions WHERE token_digest=%s",
                        (hashlib.sha256(token.encode()).digest(),))
    require(result.rowcount == 1, rule_codes.SESSION_EXPIRED, "다시 로그인하세요.", 401)


def grant_auth_role(db, role):
    """새 인증 API 전용 역할에만 적용한다. 기존 역할의 추가 권한은 변경하지 않는다."""
    for statement in (
        "GRANT USAGE ON SCHEMA game_auth TO {}",
        "GRANT SELECT,UPDATE(generation) ON game_auth.accounts TO {}",
        "GRANT SELECT,INSERT,UPDATE,DELETE ON game_auth.sessions TO {}",
    ):
        db.execute(sql.SQL(statement).format(sql.Identifier(role)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    command = parser.add_mutually_exclusive_group(required=True)
    command.add_argument("--create", metavar="LOGIN")
    command.add_argument("--grant", metavar="ROLE")
    parser.add_argument("--existing", nargs=3, metavar=("ISSUER", "SUBJECT_UUID", "OWNER"))
    args = parser.parse_args()
    if args.existing and args.create is None:
        parser.error("--existing은 --create와 함께 사용하세요.")
    with connect() as connection:
        if args.create is not None:
            create_account(connection, args.create, getpass.getpass("비밀번호: "), existing=args.existing)
        else:
            grant_auth_role(connection, args.grant)
