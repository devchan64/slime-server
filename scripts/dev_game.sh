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
readonly setup_record="$secrets/ready"
readonly engine_tool=vendor/engine_distribution.py
readonly engine_requirements=requirements.txt
readonly engine_verifier=slime_engine.verify_install

game_setup_inputs() {
    sha256sum "$engine_requirements" requirements-postgres.txt vendor/SHA256SUMS vendor/slime_engine-*.whl
}

verify_game_setup() {
    # 기록에 적힌 경로를 따라가지 않고 현재 설치 입력 전체를 같은 순서로 대조한다.
    if [[ ! -x "$python" ]]; then
        echo '게임 가상환경이 없습니다. bash scripts/dev_game.sh setup' >&2
        return 1
    fi
    "$python" -I -S -B "$engine_tool" "$engine_requirements" || return 1
    "$python" -I -B -m "$engine_verifier" vendor || return 1
    if [[ ! -f "$setup_record" ]] || ! game_setup_inputs | cmp -s - "$setup_record"; then
        echo '엔진 검증은 통과했지만 게임 Setup 기록이 없거나 설치 입력과 다릅니다. bash scripts/dev_game.sh setup' >&2
        return 1
    fi
}

if [[ $# == 0 || ${1-} == help || ${1-} == --help || ${1-} == -h || ${2-} == --help || ${2-} == -h ]]; then
    cat <<'HELP'
사용법  bash scripts/dev_game.sh <명령>
로컬 PostgreSQL 개발 환경 전용입니다. SQLite 샘플은 README의 빠른 시작을 따르세요.
  db          Docker Compose로 game-db 준비 및 시작 (15433)
  setup       DB 시작 후 의존성 설치, 콘텐츠 발행과 스키마 초기화
  check       DB 연결 없이 Setup 기록과 설치된 엔진 확인
  account 이름  자체 계정 생성 (비밀번호 입력)
  worker      정산 프로세스 실행
  api         별도 터미널에서 자체 인증 API 실행 (18080)
worker와 api는 Ctrl+C로 종료합니다. DB는 별도로 중지하세요.
HELP
    exit 0
fi
case "${1:-}" in
  db)
    mkdir -p -m 700 "$secrets"
    if [[ ! -e "$secrets/admin" ]]; then
      (set -C; umask 077; openssl rand -hex 32 > "$secrets/admin")
    fi
    exec docker compose -p slime-game-dev -f compose.dev-db.yaml up --no-deps --no-recreate --wait -d game-db
    ;;
  check) verify_game_setup ;;
  setup|account)
    export DB_USER=slime_dev_owner DB_PASSWORD_FILE="$secrets/admin"
    if [[ "$1" == account ]]; then
      exec "$python" -m app.postgres_accounts --create "${2:?로그인 이름이 필요합니다}"
    fi
    [[ -s "$DB_PASSWORD_FILE" ]] || { echo "game-db를 먼저 시작하세요."; exit 1; }
    python3 -I -S -B "$engine_tool" "$engine_requirements"
    if [[ ! -x "$python" ]]; then python3 -m venv .venv; fi
    "$python" -m pip install -r "$engine_requirements" -r requirements-postgres.txt
    "$python" -I -S -B "$engine_tool" "$engine_requirements" --repair
    "$python" -I -B -m "$engine_verifier" vendor
    "$python" -m app.content_release
    "$python" -m app.story_release --assets "$SLIME_STORY_ASSET_ROOT"
    "$python" -m app.dev_game_setup
    game_setup_inputs > "$secrets/ready.tmp"
    mv "$secrets/ready.tmp" "$setup_record"
    ;;
  api|worker)
    export DB_USER="slime_dev_$1" DB_PASSWORD_FILE="$secrets/$1"
    [[ -s "$DB_PASSWORD_FILE" ]] && verify_game_setup || {
      echo "api 또는 worker의 Setup을 먼저 실행하세요."; exit 1;
    }
    launcher=("$python" -m app.game_map_session)
    if [[ "$1" == worker ]]; then exec "${launcher[@]}" -m app.postgres_worker; fi
    exec "${launcher[@]}" -m uvicorn app.postgres_game_api:create_game_api --factory --host 127.0.0.1 --port 18080
    ;;
  *) echo '사용법: bash scripts/dev_game.sh db|setup|check|api|worker|account 이름'; exit 2 ;;
esac
