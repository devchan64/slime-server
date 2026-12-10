"""커뮤니티 인증과 게임 API의 공통 진입점."""
from contextlib import asynccontextmanager, closing
import os
from pathlib import Path
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from app.community_accounts import (
    authenticate_player_session, issue_player_session, migrate_account_tables, open_community_database,
)
from app.community_encounter import attack_encounter, load_encounter, read_encounter
from app.community_world import enter_world, migrate_world_tables, move_in_world, submit_exploration
from app.world_table import load_community_map, load_community_world_table


class LoginCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login_name: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


class ExplorationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    revision: int = Field(strict=True, ge=0)


class RevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)


class MoveRequest(RevisionRequest):
    model_config = ConfigDict(extra="forbid", strict=True)
    column: int
    row: int
    revision: int = Field(ge=0)


def create_community_api():
    database_path = Path(os.environ["SLIME_DATABASE_PATH"])
    table_path = Path(os.environ.get("SLIME_WORLD_TABLE", Path(__file__).resolve().parents[1] / "config/community-world.yaml"))

    @asynccontextmanager
    async def lifespan(application):
        application.state.surface = load_community_map(os.environ.get("SLIME_WORLD_MAP", Path(__file__).resolve().parents[1] / "config/community-map.yaml"))
        application.state.encounter = load_encounter(os.environ.get("SLIME_ENCOUNTER_TABLE", Path(__file__).resolve().parents[1] / "config/community-encounter.yaml"), application.state.surface)
        application.state.world = load_community_world_table(table_path)
        with closing(open_community_database(database_path)) as database:
            migrate_account_tables(database)
            migrate_world_tables(database)
        yield

    application = FastAPI(lifespan=lifespan)

    def current_player(authorization: str = Header(default="")):
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "게임 세션이 필요합니다.")
        with closing(open_community_database(database_path)) as database:
            try:
                return authenticate_player_session(database, token)
            except PermissionError as error:
                raise HTTPException(401, str(error)) from error

    @application.post("/v1/auth/community/login")
    def login(credentials: LoginCredentials, response: Response):
        with closing(open_community_database(database_path)) as database:
            try:
                session = issue_player_session(database, credentials.login_name, credentials.password)
            except PermissionError as error:
                raise HTTPException(401, str(error)) from error
        response.headers["Cache-Control"] = "no-store"
        return session

    @application.post("/v1/auth/session")
    def session(player_id: str = Depends(current_player)):
        return {"user_id": player_id, "generation": 1}

    def player_world(database, player_id):
        state = enter_world(database, player_id, application.state.world, application.state.surface)
        state["encounter"] = read_encounter(database, player_id, application.state.encounter)
        return state

    @application.post("/v1/community/attack")
    def attack(command: RevisionRequest, player_id: str = Depends(current_player)):
        with closing(open_community_database(database_path)) as database:
            try:
                attack_encounter(database, player_id, command.revision, application.state.encounter)
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
            return player_world(database, player_id)

    @application.get("/v1/community/world")
    def world(player_id: str = Depends(current_player)):
        with closing(open_community_database(database_path)) as database:
            return player_world(database, player_id)

    @application.post("/v1/community/move")
    def move(command: MoveRequest, player_id: str = Depends(current_player)):
        with closing(open_community_database(database_path)) as database:
            try:
                move_in_world(database, player_id, {"column": command.column, "row": command.row},
                              command.revision, application.state.surface)
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
            return player_world(database, player_id)

    @application.post("/v1/community/explorations")
    def explore(command: ExplorationRequest, player_id: str = Depends(current_player)):
        with closing(open_community_database(database_path)) as database:
            try:
                return submit_exploration(database, player_id, str(command.requestId),
                                          command.revision, application.state.world)
            except ValueError as error:
                raise HTTPException(409, str(error)) from error

    client_directory = os.environ.get("SLIME_CLIENT_DIST")
    if client_directory:
        application.mount("/", StaticFiles(directory=client_directory, html=True), name="community-client")

    return application
