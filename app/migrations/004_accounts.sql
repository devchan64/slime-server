-- 기존 외부 인증 계정과 자체 운영 계정은 같은 게임 식별자 공간을 사용한다.
CREATE SCHEMA IF NOT EXISTS game_auth;
CREATE TABLE game_auth.accounts (
    account_id text PRIMARY KEY REFERENCES game.cognito_players(player_id) ON DELETE CASCADE,
    login_name text UNIQUE NOT NULL CHECK (length(login_name) BETWEEN 1 AND 80),
    password_salt bytea NOT NULL CHECK (octet_length(password_salt) = 16),
    password_digest bytea NOT NULL CHECK (octet_length(password_digest) = 64),
    generation bigint NOT NULL DEFAULT 0,
    enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE game_auth.sessions (
    account_id text PRIMARY KEY REFERENCES game_auth.accounts(account_id) ON DELETE CASCADE,
    token_digest bytea UNIQUE NOT NULL CHECK (octet_length(token_digest) = 32),
    generation bigint NOT NULL,
    expires_at timestamptz NOT NULL
);

-- 계정을 다시 활성화해도 차단 이전에 발급한 세션은 복원하지 않는다.
CREATE FUNCTION game_auth.invalidate_generation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.generation := OLD.generation + 1;
    RETURN NEW;
END;
$$;
CREATE TRIGGER invalidate_generation
    BEFORE UPDATE OF enabled, password_digest ON game_auth.accounts
    FOR EACH ROW WHEN (OLD.enabled IS DISTINCT FROM NEW.enabled OR
                       OLD.password_digest IS DISTINCT FROM NEW.password_digest)
    EXECUTE FUNCTION game_auth.invalidate_generation();
