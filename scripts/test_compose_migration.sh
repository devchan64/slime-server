#!/usr/bin/env bash
# 이미 빌드한 공개 샘플의 로컬 digest만 사용한다. 실제 DB와 레지스트리에는 연결하지 않는다.
set -euo pipefail
cd "$(dirname "$0")/.."
readonly image="${1:?로컬 PostgreSQL 게임 이미지 태그 필요}"
readonly project="slime-migration-$(openssl rand -hex 8)"
readonly digest_format='{{index .RepoDigests 0}}'
reference=$(docker image inspect --format "$digest_format" "$image")
[[ "$reference" == *@sha256:* ]]
export GAME_REPOSITORY="${reference%@*}" GAME_SHA256="${reference##*:}"
export DB_HOST=db DB_NAME=migration_test DB_PORT=5432 GAME_API_USER=test_api GAME_WORKER_USER=test_worker
export SLIME_SECURITY_MODE=off SLIME_REALTIME_ORIGINS=https://game.example.org SLIME_API_PORT=0
export GAME_MIGRATION_USER=postgres COMPOSE_PROFILES=
work=$(mktemp -d)
export GAME_MIGRATION_PASSWORD_FILE="$work/admin" GAME_API_PASSWORD_FILE="$work/api" GAME_WORKER_PASSWORD_FILE="$work/worker"
readonly compose=(docker compose --env-file /dev/null -p "$project" -f compose.postgres.yaml -f compose.release.yaml -f compose.migrate.yaml -f tests/compose.migration.yaml)
cleanup_migration_test() {
    "${compose[@]}" --profile '*' down -v
    unlink "$GAME_MIGRATION_PASSWORD_FILE"
    unlink "$GAME_API_PASSWORD_FILE"
    unlink "$GAME_WORKER_PASSWORD_FILE"
    rmdir "$work"
}
trap cleanup_migration_test EXIT
for file in "$GAME_MIGRATION_PASSWORD_FILE" "$GAME_API_PASSWORD_FILE" "$GAME_WORKER_PASSWORD_FILE"; do
    openssl rand -hex 24 > "$file"
    chmod 444 "$file"
done
"${compose[@]}" up --wait --no-build db
"${compose[@]}" exec -T db psql -v ON_ERROR_STOP=1 -U postgres -d "$DB_NAME" <<SQL
CREATE ROLE test_api LOGIN PASSWORD '$(cat "$GAME_API_PASSWORD_FILE")';
CREATE ROLE test_worker LOGIN PASSWORD '$(cat "$GAME_WORKER_PASSWORD_FILE")';
SQL
readonly setup=("${compose[@]}" run --rm --no-deps --pull never migrate)
"${setup[@]}"
"${setup[@]}"
"${setup[@]}" python -m app.game_roles --api "$GAME_API_USER" --worker "$GAME_WORKER_USER"
"${compose[@]}" up -d --no-build --pull never
test -z "$("${compose[@]}" --profile active ps -q worker)"
if ! "${compose[@]}" --profile active up --no-build --pull never --wait --wait-timeout 240; then
    "${compose[@]}" --profile active logs api worker
    exit 1
fi
"${compose[@]}" --profile active stop worker
worker_id=$("${compose[@]}" --profile active ps -aq worker)
test "$(docker inspect --format '{{.State.ExitCode}}' "$worker_id")" = 0
