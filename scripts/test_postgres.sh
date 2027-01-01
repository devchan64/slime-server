#!/usr/bin/env bash
# 외부 DB 설정을 사용하지 않는 일회성 PostgreSQL 검사
set -euo pipefail
cd "$(dirname "$0")/.."
secret=$(mktemp)
container=''
cleanup() {
    if [[ -n "$container" ]]; then docker stop "$container" >/dev/null; fi
    unlink "$secret"
}
trap cleanup EXIT
python -c 'import secrets; print(secrets.token_hex(24))' > "$secret"
container=$(POSTGRES_PASSWORD="$(cat "$secret")" docker run --rm -d \
    -e POSTGRES_USER=slime -e POSTGRES_DB=slime_test -e POSTGRES_PASSWORD \
    -p 127.0.0.1::5432 postgres:17.6-bookworm)
export DB_NAME=slime_test DB_USER=slime DB_PASSWORD_FILE="$secret" DB_HOST=127.0.0.1
export DB_PORT
DB_PORT=$(docker port "$container" 5432/tcp | cut -d: -f2)
for attempt in {1..30}; do
    if docker exec "$container" pg_isready -h 127.0.0.1 -U slime -d slime_test >/dev/null; then
        if (( $# )); then
            python -m unittest -v "$@"
        else
            python -m unittest discover -s tests -p 'postgres*cases.py' -v
        fi
        exit 0
    fi
    sleep 1
done
echo "PostgreSQL 기동 시간 초과" >&2
exit 1
