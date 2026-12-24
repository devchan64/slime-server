"""인증과 공개 월드를 같은 PostgreSQL API로 제공한다."""
from fastapi import Header
from fastapi.responses import JSONResponse
import psycopg

from app.worker_release_status import read_worker_configuration_status
from app.community_api import ExplorationRequest, MoveRequest, RevisionRequest
from app.db import connect
from app.postgres_auth_api import bearer
from app.game_extensions import create_extended_api
from app.postgres_game_players import router
from app.postgres_game_party import router as party_router
from app.postgres_game_rewards import router as reward_router
from app.postgres_game_guild import router as guild_router
from app.postgres_game_items import router as item_router, account_router
from app.postgres_game_parcels import router as parcel_router
from app.postgres_game_events.api import router as event_router
from app.postgres_game_message_api import DIRECT_MESSAGE_API_ROUTER
from app.postgres_game_costumes import router as costume_router
from app.postgres_game_encounter import router as encounter_router
from app.postgres_game_field import router as field_router, runtime_fields
from app.postgres_game_stream import router as stream_router
from app.postgres_game_travel import router as travel_router
from app.player_save_slots import PLAYER_SAVE_ROUTER, PLAYER_SAVE_V2_ROUTER
from app.postgres_game_entry import router as entry_router
from app.postgres_game import execute, load_world


def create_game_api():
    api = create_extended_api()
    api.state.fields = runtime_fields()
    for routes in (router, entry_router, event_router, DIRECT_MESSAGE_API_ROUTER, costume_router, parcel_router, reward_router, guild_router, party_router, travel_router, item_router, account_router, encounter_router, field_router, stream_router, PLAYER_SAVE_ROUTER, PLAYER_SAVE_V2_ROUTER):
        api.include_router(routes)
    world = load_world()

    @api.get("/healthz")
    def health():
        return {"ok": True}

    @api.get("/readyz")
    def ready():
        try:
            with connect() as db:
                status = read_worker_configuration_status(db)
            ok = status["matching"] > 0 and not status["mismatched"]
        except (psycopg.Error, OSError, KeyError):
            ok = False
        return JSONResponse({"ok": ok}, status_code=200 if ok else 503,
                            headers={"Cache-Control": "no-store"})

    def run(header, action, command=None):
        with connect() as db:
            return execute(db, bearer(header), world, action, command)

    @api.get("/v1/community/world")
    def read_world(authorization: str = Header(default="")):
        return run(authorization, "world")

    @api.post("/v1/community/move")
    def move(command: MoveRequest, authorization: str = Header(default="")):
        return run(authorization, "move", command)

    @api.post("/v1/community/attack")
    def attack(command: RevisionRequest, authorization: str = Header(default="")):
        return run(authorization, "attack", command)

    @api.post("/v1/community/explorations")
    def explore(command: ExplorationRequest, authorization: str = Header(default="")):
        return run(authorization, "explore", command)

    return api
