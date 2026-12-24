#!/usr/bin/env bash
# Local PostgreSQL game only. No inherited production DB settings.
set -euo pipefail
cd "$(dirname "$0")/.."
export APP_ENV=dev DB_HOST=127.0.0.1 DB_PORT=15433 DB_NAME=slime_dev
export SLIME_MAP_ASSET_ROOT="$PWD/../slime-assets/assets/maps"
export SLIME_STORY_ASSET_ROOT="$PWD/../slime-assets"
export SLIME_REALTIME_ORIGINS="${SLIME_REALTIME_ORIGINS:-http://127.0.0.1:8080,http://localhost:8080}"
secrets="$PWD/.local/dev-game"
python=.venv/bin/python
case "${1:-}" in
  db)
    mkdir -p -m 700 "$secrets"
    if [[ ! -e "$secrets/admin" ]]; then
      (set -C; umask 077; openssl rand -hex 32 > "$secrets/admin")
    fi
    exec docker compose -p slime-game-dev -f compose.dev-db.yaml up --no-deps --no-recreate --wait -d game-db
    ;;
  setup|account)
    export DB_USER=slime_dev_owner DB_PASSWORD_FILE="$secrets/admin"
    if [[ "$1" == account ]]; then
      exec "$python" -m app.postgres_accounts --create "${2:?로그인 이름이 필요합니다}"
    fi
    [[ -s "$DB_PASSWORD_FILE" ]] || { echo "game-db를 먼저 시작하세요."; exit 1; }
    if [[ ! -x "$python" ]]; then python3 -m venv .venv; fi
    "$python" -m pip install -r requirements.txt -r requirements-postgres.txt
    "$python" -m app.content_release
    "$python" -m app.story_release --assets "$SLIME_STORY_ASSET_ROOT"
    "$python" -m app.dev_game_setup
    sha256sum requirements.txt requirements-postgres.txt > "$secrets/ready.tmp"
    mv "$secrets/ready.tmp" "$secrets/ready"
    ;;
  api|worker)
    export DB_USER="slime_dev_$1" DB_PASSWORD_FILE="$secrets/$1"
    [[ -x "$python" && -s "$DB_PASSWORD_FILE" && -f "$secrets/ready" ]] && sha256sum --check --status "$secrets/ready" || {
      echo "api 또는 worker의 Setup을 먼저 실행하세요."; exit 1;
    }
    if [[ "$1" == worker ]]; then exec "$python" -m app.postgres_worker; fi
    exec "$python" -m uvicorn app.postgres_game_api:create_game_api --factory --host 127.0.0.1 --port 18080
    ;;
  *) echo '사용법: bash scripts/dev_game.sh db|setup|api|worker|account 이름'; exit 2 ;;
esac
