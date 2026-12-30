"""PostgreSQL 자체 운영 인증 API."""
from app import rule_codes
from fastapi import FastAPI, Header, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.login_credentials import LoginCredentials
from app.db import connect
from app.runtime_options import configure_official_protection
from app.postgres_accounts import authenticate, issue_session, logout
from app.rule_errors import RuleError, require


def bearer(header):
    scheme, _, token = header.partition(" ")
    require(scheme.lower() == "bearer" and token and len(token) <= 256,
            rule_codes.UNAUTHENTICATED, "로그인이 필요합니다.", 401)
    return token


def create_auth_api(*, lifespan=None):
    api = FastAPI(lifespan=lifespan)
    configure_official_protection(api)

    @api.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return JSONResponse({"detail": "입력 형식을 확인하세요."}, status_code=422)

    @api.exception_handler(RuleError)
    async def error(request, exc):
        payload = dict(code=exc.code, detail=exc.message)
        if exc.messages:
            payload.update(messages=exc.messages)
        return JSONResponse(payload, status_code=exc.status)

    @api.post("/v1/auth/community/login")
    def login(credentials: LoginCredentials, response: Response):
        response.headers["Cache-Control"] = "no-store"
        with connect() as db:
            return issue_session(db, credentials.login_name, credentials.password)

    @api.post("/v1/auth/session")
    def session(authorization: str = Header(default="")):
        with connect() as db:
            return authenticate(db, bearer(authorization))

    @api.post("/v1/auth/logout", status_code=204)
    def end(authorization: str = Header(default="")):
        with connect() as db:
            logout(db, bearer(authorization))
        return Response(status_code=204)

    return api
