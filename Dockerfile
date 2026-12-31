FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS base
WORKDIR /srv/slime

FROM base AS postgres-migrate
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements-postgres.txt .
RUN pip install --no-cache-dir -r requirements-postgres.txt && useradd --system --uid 10001 slime
COPY LICENSE ./LICENSE
COPY --chmod=u=rwX,go=rX app/__init__.py app/db.py ./app/
COPY --chmod=u=rwX,go=rX app/migrations/ ./app/migrations/
USER slime
CMD ["python", "-m", "app.db"]

FROM postgres-migrate AS postgres-auth
USER root
COPY requirements.txt .
COPY vendor/ ./vendor/
RUN python -I -S -B vendor/engine_distribution.py requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt
RUN python -I -B -m slime_engine.verify_install vendor
COPY --chmod=u=rwX,go=rX app/community_accounts.py app/runtime_options.py app/login_credentials.py app/account_ownership.py app/rule_errors.py app/rule_codes.py app/postgres_accounts.py app/postgres_auth_api.py ./app/
USER slime
EXPOSE 18080
CMD ["python", "-m", "uvicorn", "app.postgres_auth_api:create_auth_api", "--factory", "--host", "0.0.0.0", "--port", "18080"]

FROM postgres-auth AS postgres-game
# 게임 이미지의 최상위 Python 모듈은 .dockerignore의 명시적 허용 목록으로 제한한다.
COPY --chmod=u=rwX,go=rX app/*.py ./app/
COPY --chmod=u=rwX,go=rX app/depot-main.json app/first-hunt-main.json ./app/
COPY --chmod=u=rwX,go=rX app/application/*.py ./app/application/
COPY --chmod=u=rwX,go=rX app/repositories/*.py ./app/repositories/
COPY --chmod=u=rwX,go=rX app/story_engine/*.py ./app/story_engine/
COPY --chmod=u=rwX,go=rX app/postgres_game_events/*.py ./app/postgres_game_events/
COPY --chmod=u=rwX,go=rX ledger/story/garam-main.json ./ledger/story/
COPY --chmod=u=rwX,go=rX map-data.lock.yaml .
COPY --chmod=u=rwX,go=rX app/domain/*.py ./app/domain/
RUN python -m app.story_release
COPY --chmod=u=rwX,go=rX config/ ./config/
COPY --chmod=u=rwX,go=rX ledger/ ./ledger/
COPY --chmod=u=rwX,go=rX deploy/game-ledger.json deploy/initial-player.json deploy/world-series.json ./deploy/
RUN python -m app.content_release
RUN python -c "from app.postgres_game_api import create_game_api; from app.postgres_worker import run; from app import story_confirmations, story_continuation"
CMD ["python", "-m", "uvicorn", "app.postgres_game_api:create_game_api", "--factory", "--host", "0.0.0.0", "--port", "18080"]

# 검증된 에셋만 별도 빌드 컨텍스트로 받는다. 기본 샘플은 이 단계를 사용하지 않는다.
FROM postgres-game AS postgres-world
COPY --from=world-input --chmod=u=rwX,go=rX / /srv/world/
ENV SLIME_MAP_ASSET_ROOT=/srv/world/assets/maps SLIME_STORY_ASSET_ROOT=/srv/world
RUN python -m app.story_release --assets /srv/world

FROM base AS community
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 SLIME_DATABASE_PATH=/var/lib/slime/world.sqlite3
COPY requirements.txt .
COPY vendor/ ./vendor/
RUN python -I -S -B vendor/engine_distribution.py requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt
RUN python -I -B -m slime_engine.verify_install vendor
RUN useradd --system --uid 10001 slime && install -d -o slime /var/lib/slime
COPY LICENSE ./LICENSE
COPY --chmod=u=rwX,go=rX app/__init__.py app/channel_addresses.py app/runtime_options.py app/login_credentials.py app/config_documents.py app/community_*.py app/world_table.py app/game_ledger.py ./app/
COPY --chmod=u=rwX,go=rX app/domain/*.py ./app/domain/
COPY --chmod=u=rwX,go=rX config/ ./config/
COPY --chmod=u=rwX,go=rX ledger/ ./ledger/
RUN python -m app.game_ledger
USER slime
EXPOSE 18080
CMD ["python", "-m", "uvicorn", "app.community_api:create_community_api", "--factory", "--host", "0.0.0.0", "--port", "18080"]
