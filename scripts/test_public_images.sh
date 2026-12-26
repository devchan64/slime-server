#!/usr/bin/env bash
# 배포 이미지에 포함된 모듈만 사용한다. 실행 시 네트워크와 실제 DB는 연결하지 않는다.
set -euo pipefail
cd "$(dirname "$0")/.."

readonly community_target=community
readonly game_target=postgres-game
readonly receipt_test=test_community_receipts.py
readonly isolated=(--rm --network none --read-only --tmpfs /tmp -e PYTHONDONTWRITEBYTECODE=1)

build_image() {
    local target=$1
    docker build --quiet --target "$target" .
}

check_engine() {
    local image=$1
    docker run "${isolated[@]}" "$image" python -c '
from importlib.util import find_spec
import slime_engine

if find_spec("slime_core") is not None:
    raise SystemExit("폐기한 slime_core 패키지가 이미지에 남았습니다.")
print("slime_engine", slime_engine.__version__)
'
}

community_image=$(build_image "$community_target")
check_engine "$community_image"
docker run "${isolated[@]}" \
    --mount "type=bind,src=$PWD/tests/$receipt_test,dst=/srv/slime/tests/$receipt_test,readonly" \
    "$community_image" python -m unittest discover -s tests -p "$receipt_test"

game_image=$(build_image "$game_target")
check_engine "$game_image"
docker run "${isolated[@]}" "$game_image" python -c '
from app.postgres_game_api import create_game_api
from app.postgres_worker import run

create_game_api()
print("PostgreSQL 게임 API 생성 및 worker 로드 완료")
'
