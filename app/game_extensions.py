"""공식 배포에서만 주입되는 게임 API 확장과 공개 상태 조회."""
from importlib import import_module
import logging
import os

from fastapi import Depends, Header, Request
from fastapi.responses import JSONResponse

from app.db import connect
from app.postgres_accounts import authenticate
from app.postgres_auth_api import bearer, create_auth_api
from app.postgres_game_chat import player_context, router as chat_router


def current_session(authorization: str = Header(default="")):
    with connect() as db:
        return authenticate(db, bearer(authorization))


def create_extended_api():
    extension = None
    if os.getenv("SLIME_SPONSOR_SERVER_URL", "").strip():
        try:
            extension = import_module("slime_sponsor_bridge")
        except ImportError:
            logging.getLogger(__name__).warning("후원 연동 모듈을 불러오지 못해 후원을 비활성화합니다.")
    api = create_auth_api(lifespan=extension.lifespan if extension else None)
    api.include_router(chat_router)
    if extension:
        extension.install(api, current_session, player_context)

    @api.get("/v1/sponsorship/status")
    def status(request: Request, session=Depends(current_session)):
        client = getattr(request.app.state, "sponsor_service_client", None)
        return JSONResponse({"enabled": bool(client and client.service_is_ready)},
                            headers={"Cache-Control": "no-store"})

    return api
