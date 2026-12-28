"""인증과 공개 월드를 같은 PostgreSQL API로 제공한다."""
import logging
from threading import Lock
from time import monotonic

from fastapi import Header
from fastapi.responses import JSONResponse
import psycopg

from app.worker_release_status import WORKER_HEARTBEAT_MAX_AGE_SECONDS, read_worker_configuration_status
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


READY_PATH = "/readyz"
WARNING_INTERVAL_SECONDS = 60
MATCHING = "matching"
MISMATCHED = "mismatched"
CONTENT_MISMATCHES = "content_mismatches"
SCHEMA_MISMATCHES = "schema_mismatches"
logger = logging.getLogger(__name__)


def readiness_failure() -> str | None:
    """접속 정보가 포함될 수 있는 예외 원문은 기록하지 않는다."""
    try:
        with connect() as db:
            status = read_worker_configuration_status(db)
        matching = status[MATCHING]
        mismatched = status[MISMATCHED]
        if mismatched:
            return (f"worker 설정 불일치 matching={matching} mismatched={mismatched} "
                    f"content_mismatches={status[CONTENT_MISMATCHES]} "
                    f"schema_mismatches={status[SCHEMA_MISMATCHES]}")
        if not matching:
            return f"최근 {WORKER_HEARTBEAT_MAX_AGE_SECONDS}초 이내 유효한 worker heartbeat 없음"
    except psycopg.Error as error:
        return f"DB 오류 {type(error).__name__} sqlstate={error.sqlstate}"
    except OSError as error:
        return f"시스템 오류 {type(error).__name__} errno={error.errno}"
    except KeyError:
        return "DB 연결 설정 또는 worker 조회 결과에 필수 키 누락"
    return None


def create_game_api():
    api = create_extended_api()
    api.state.fields = runtime_fields()
    for routes in (router, entry_router, event_router, DIRECT_MESSAGE_API_ROUTER, costume_router, parcel_router, reward_router, guild_router, party_router, travel_router, item_router, account_router, encounter_router, field_router, stream_router, PLAYER_SAVE_ROUTER, PLAYER_SAVE_V2_ROUTER):
        api.include_router(routes)
    world = load_world()

    @api.get("/healthz")
    def health():
        return {"ok": True}

    readiness_lock = Lock()
    last_failure = None
    next_warning = 0.0

    @api.get(READY_PATH)
    def ready():
        """같은 장애는 분당 한 번만 기록하고 복구 후 재발하면 즉시 기록한다."""
        nonlocal last_failure, next_warning
        failure = readiness_failure()
        ok = failure is None
        with readiness_lock:
            now = monotonic()
            if failure and (failure != last_failure or now >= next_warning):
                logger.warning("%s 503 %s", READY_PATH, failure)
                next_warning = now + WARNING_INTERVAL_SECONDS
            last_failure = failure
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
