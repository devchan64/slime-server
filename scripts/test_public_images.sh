#!/usr/bin/env bash
# 배포 이미지에 포함된 모듈만 사용한다. 실행 시 네트워크와 실제 DB는 연결하지 않는다.
set -euo pipefail
cd "$(dirname "$0")/.."

readonly community_target=community
readonly game_target=postgres-game
readonly engine_test=test_engine_package.py
readonly receipt_test=test_community_receipts.py
readonly isolated=(--rm --network none --read-only --tmpfs /tmp -e PYTHONDONTWRITEBYTECODE=1)

build_image() {
    local target=$1
    docker build --quiet --target "$target" .
}

run_image_test() {
    local image=$1 test_file=$2
    # 테스트 한 파일만 주입해 호스트의 app이나 엔진 소스가 누락을 가리지 않게 한다.
    docker run "${isolated[@]}" \
        --mount "type=bind,src=$PWD/tests/$test_file,dst=/srv/slime/tests/$test_file,readonly" \
        "$image" python -m unittest discover -s tests -p "$test_file"
}

check_engine() {
    local image=$1
    docker run "${isolated[@]}" "$image" python -m slime_engine.verify_install vendor
    run_image_test "$image" "$engine_test"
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
run_image_test "$community_image" "$receipt_test"

game_image=$(build_image "$game_target")
check_engine "$game_image"
docker run "${isolated[@]}" "$game_image" python -c '
from app.postgres_game_api import create_game_api
from app.postgres_worker import run

create_game_api()
print("PostgreSQL 게임 API 생성 및 worker 로드 완료")
'
