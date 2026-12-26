FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS base
WORKDIR /srv/slime

FROM base AS postgres-migrate
COPY requirements-postgres.txt .
RUN pip install --no-cache-dir -r requirements-postgres.txt && useradd --system --uid 10001 slime
COPY LICENSE ./LICENSE
COPY app/__init__.py app/db.py ./app/
COPY app/migrations/ ./app/migrations/
USER slime
CMD ["python", "-m", "app.db"]

FROM postgres-migrate AS postgres-auth
USER root
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chmod=644 app/community_accounts.py app/runtime_options.py app/login_credentials.py app/account_ownership.py app/rule_errors.py app/rule_codes.py app/postgres_accounts.py app/postgres_auth_api.py ./app/
USER slime
EXPOSE 18080
CMD ["python", "-m", "uvicorn", "app.postgres_auth_api:create_auth_api", "--factory", "--host", "0.0.0.0", "--port", "18080"]

FROM postgres-auth AS postgres-game
# 게임 이미지의 최상위 Python 모듈은 .dockerignore의 명시적 허용 목록으로 제한한다.
COPY --chmod=644 app/*.py ./app/
COPY --chmod=644 app/depot-main.json ./app/
COPY app/application/*.py ./app/application/
COPY app/repositories/*.py ./app/repositories/
COPY app/story_engine/*.py ./app/story_engine/
COPY app/postgres_game_events/*.py ./app/postgres_game_events/
COPY ledger/story/garam-main.json ./ledger/story/
COPY map-data.lock.yaml .
RUN python -m app.story_release
COPY app/domain/*.py ./app/domain/
COPY slime_engine/ ./slime_engine/
COPY slime-engine.lock.json ./
COPY scripts/verify_engine.py ./scripts/
RUN python scripts/verify_engine.py
COPY slime_core/ ./slime_core/
COPY --chmod=644 slime_core/*.py ./slime_core/
COPY config/ ./config/
COPY ledger/ ./ledger/
COPY deploy/game-ledger.json deploy/initial-player.json deploy/world-series.json ./deploy/
RUN python -m app.content_release
RUN python -c "from app.postgres_game_api import create_game_api; from app.postgres_worker import run; from app import story_confirmations, story_continuation"
CMD ["python", "-m", "uvicorn", "app.postgres_game_api:create_game_api", "--factory", "--host", "0.0.0.0", "--port", "18080"]

FROM base AS community
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 SLIME_DATABASE_PATH=/var/lib/slime/world.sqlite3
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --uid 10001 slime && install -d -o slime /var/lib/slime
COPY LICENSE ./LICENSE
COPY app/__init__.py app/channel_addresses.py app/runtime_options.py app/login_credentials.py app/config_documents.py app/community_*.py app/world_table.py app/game_ledger.py ./app/
COPY app/domain/*.py ./app/domain/
COPY slime_engine/ ./slime_engine/
COPY slime-engine.lock.json ./
COPY scripts/verify_engine.py ./scripts/
RUN python scripts/verify_engine.py
COPY slime_core/ ./slime_core/
COPY config/ ./config/
COPY ledger/ ./ledger/
RUN python -m app.game_ledger
USER slime
EXPOSE 18080
CMD ["python", "-m", "uvicorn", "app.community_api:create_community_api", "--factory", "--host", "0.0.0.0", "--port", "18080"]
