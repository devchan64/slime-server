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
COPY --chmod=644 app/community_accounts.py app/runtime_options.py app/login_credentials.py app/account_ownership.py app/rule_errors.py app/postgres_accounts.py app/postgres_auth_api.py ./app/
USER slime
EXPOSE 18080
CMD ["python", "-m", "uvicorn", "app.postgres_auth_api:create_auth_api", "--factory", "--host", "0.0.0.0", "--port", "18080"]

FROM postgres-auth AS postgres-game
COPY --chmod=644 app/story_companions.py app/story_depot.py app/depot-main.json app/story_live.py ./app/
COPY --chmod=644 app/map_asset_source.py app/story_release.py app/config_documents.py ./app/
COPY app/story_engine/*.py ./app/story_engine/
COPY app/postgres_game_events/*.py ./app/postgres_game_events/
COPY story/garam-main.json ./story/
COPY map-data.lock.yaml .
RUN python -m app.story_release
COPY --chmod=644 app/game_extensions.py app/channel_jobs.py app/battle_damage.py app/battle_preparation_deadlines.py app/postgres_game*.py app/waypoints.py app/field_monster_view.py app/player_save_slots.py app/longsword_identifiers.py app/postgres_worker.py app/game_roles.py ./app/
COPY --chmod=644 app/channel_addresses.py app/config_documents.py app/community_*.py app/world_table.py ./app/
COPY slime_core/ ./slime_core/
COPY --chmod=644 slime_core/*.py ./slime_core/
COPY config/ ./config/
COPY ledger/ ./ledger/
COPY deploy/game-ledger.json deploy/initial-player.json deploy/world-series.json ./deploy/
COPY --chmod=644 app/game_config.py app/game_ledger.py app/content_release.py app/worker_release_status.py ./app/
RUN python -m app.content_release
RUN python -c "from app.postgres_game_api import create_game_api"
CMD ["python", "-m", "uvicorn", "app.postgres_game_api:create_game_api", "--factory", "--host", "0.0.0.0", "--port", "18080"]

FROM base AS community
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 SLIME_DATABASE_PATH=/var/lib/slime/world.sqlite3
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --uid 10001 slime && install -d -o slime /var/lib/slime
COPY LICENSE ./LICENSE
COPY app/__init__.py app/channel_addresses.py app/runtime_options.py app/login_credentials.py app/config_documents.py app/community_*.py app/world_table.py app/game_ledger.py ./app/
COPY slime_core/ ./slime_core/
COPY config/ ./config/
COPY ledger/ ./ledger/
RUN python -m app.game_ledger
USER slime
EXPOSE 18080
CMD ["python", "-m", "uvicorn", "app.community_api:create_community_api", "--factory", "--host", "0.0.0.0", "--port", "18080"]
