"""자체 운영 계정의 첫 시즌 캐릭터와 월드 입장 명령."""

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import field_story, story_fields, world_fields
from app.domain import world_gear
from app.domain import world_channels
from app.domain import story_regions
from app.story_playback import release as garam_release
from app.story_release import map_ids
from slime_engine.layout import CONNECTIONS, TARGET
from app import rule_codes, world_commands
from app.application import tracking, inheritance_choice, season_shop
from app.application.sessions import account_music_volume, lock_session, selected_roster
from app.application.world_entry import ENTER_WORLD as ENTER_WORLD
from app.application.world_entry import SEOUL as SEOUL
from app.application.world_entry import create as create
from app.application.world_entry import daily_points as daily_points
from app.application.world_entry import execute as execute
from app.application.world_entry import initial as initial
from app.application.world_entry import read_hunts as read_hunts
from app.application.world_entry import recover_tower_position as recover_tower_position
from app.application.world_entry import transition as transition
from app.application.world_entry import update_presence as update_presence
from app.battle_commands import Cell, Command, Reserve
from app.channel_addresses import normalize_channel_address
from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game_players import access_token
from app.postgres_game_population import channels
from app.rule_errors import require

router = APIRouter()


class Create(Command):
    nickname: str

    @field_validator("nickname")
    @classmethod
    def validate_name(cls, value):
        value = value.strip()
        if not 1 <= len(value) <= 20 or not value.isprintable():
            raise ValueError("이름을 확인하세요.")
        return value


class Join(Command):
    channelId: str | None = Field(default=None, min_length=1, max_length=100)
    address: str | None = Field(default=None, min_length=2, max_length=100)

    @model_validator(mode="after")
    def target(self):
        if (self.channelId is None) == (self.address is None):
            raise ValueError("채널 ID 또는 주소 중 하나를 지정하세요.")
        if self.address:
            self.address = normalize_channel_address(self.address)
        return self


@router.post("/v2/players/me")
def new_player(body: Create, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.PLAYER)


@router.get("/v1/channels")
def listing(token=Depends(access_token)):
    with connect() as db:
        _, player, _ = selected_roster(db, lock_session(db, token))
        return [entry for entry in channels(db, database_time(db))
                if world_channels.accepts(player["data"], entry["id"])
                and story_fields.belongs_to_story(player["data"], entry["mapDefinitionId"])]


@router.post("/v1/channels/joins")
def join(body: Join, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.CHANNEL_JOIN)


def world_handler(kind):
    def handle(body: Command, request: Request, token=Depends(access_token)):
        return execute(token, request.app.state.fields, body, kind)

    return handle


for name in (ENTER_WORLD, world_commands.AWAY, world_commands.RESUME):
    router.add_api_route("/v1/world/" + name, world_handler(name), methods=["POST"], name=name)


def presence(token, activity, fields):
    with connect() as db:
        session, player, _ = selected_roster(db, lock_session(db, token))
        return update_presence(db, session, player, activity, fields)


@router.post("/v1/sessions/heartbeat")
def heartbeat(request: Request, token=Depends(access_token)):
    return presence(token, False, request.app.state.fields)


@router.post("/v1/sessions/activity")
def activity(request: Request, token=Depends(access_token)):
    return presence(token, True, request.app.state.fields)


class Allocate(Command):
    attribute: str


class GrowSkill(Command):
    skill: str = Field(pattern=r"^[a-z][a-z0-9_]*$", min_length=1, max_length=100)


@router.post("/v2/players/me/attributes")
def attributes(request: Request, body: Allocate, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.ALLOCATE)


@router.post("/v2/players/me/skills")
def skills(request: Request, body: GrowSkill, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.GROW_SKILL)


@router.get("/v2/players/me/automatic-pattern")
def pattern(token=Depends(access_token)):
    with connect() as db:
        _, player, _ = selected_roster(db, lock_session(db, token))
        data = player["data"]
        return dict(playerVersion=data["version"], pattern=data.get("automaticPattern"))


STORY_SCENES = "scenes"
SCENE_BINDINGS = "bindings"
VISIT_BINDINGS = ("regions", "positions", "encounters")
# 장면 좌표가 없는 통과 지역은 양쪽 방문지가 모두 있는 실행본에서만 노출한다.
GARAM_TRANSIT_MAPS = {
    ("windknot", "salt-flat"): ("windknot-road", "whiteridge-pass"),
}


def garam_visit_maps():
    """이동·인계·조우 위치와 그 사이의 필수 경유지를 수집한다. 연출 배경은 제외한다."""
    document, _ = garam_release()
    visits = {
        destination
        for scene in document[STORY_SCENES].values()
        for kind in VISIT_BINDINGS
        for destination in map_ids(scene.get(SCENE_BINDINGS, {}).get(kind))
    }
    transit = {key for endpoints, path in GARAM_TRANSIT_MAPS.items()
               if visits.issuperset(endpoints) for key in path}
    return visits | transit


def world_map_nodes(data, fields, version):
    """월드맵에서만 가람편 방문지와 그 사이의 연결을 노출한다. 공용 필드 원본은 유지한다."""
    fields = world_fields.for_player(fields, data)
    visits = garam_visit_maps() if story_regions.current_story(data) == story_regions.GARAM else None
    visible = {
        key: field_story.visible_map(data, field[f"worldV{version}"])
        for key, field in fields.items()
        if story_fields.belongs_to_story(data, key) and (visits is None or key in visits)
    }
    for node in visible.values():
        node[CONNECTIONS] = [link for link in node[CONNECTIONS] if link[TARGET] in visible]
    return list(visible.values())


def world_catalog(token, fields, version):
    with connect() as db:
        _, player, _ = selected_roster(db, lock_session(db, token))
    require(fields, rule_codes.WORLD_UNAVAILABLE, "맵을 초기화하세요.", 503)
    data = player["data"]
    nodes = world_map_nodes(data, fields, version)
    return dict(version=version + 1, maps=nodes)


@router.get("/v1/maps/world")
def world_v1(request: Request, token=Depends(access_token)):
    return world_catalog(token, request.app.state.fields, 1)


@router.get("/v2/maps/world")
def world_v2(request: Request, token=Depends(access_token)):
    return world_catalog(token, request.app.state.fields, 2)


@router.get("/v1/maps/route")
def world_route(request: Request, destination: str = Query(min_length=1, max_length=100), token=Depends(access_token)):
    """계정 잠금 중 출발점만 확정하고, 잠금을 놓은 뒤 정적 지형에서 비용을 비교한다."""
    from app.application.world_navigation import route_origin
    from app.world_routes import compare, protected

    fields = request.app.state.fields
    with connect() as db:
        _, player, _ = selected_roster(db, lock_session(db, token))
        data = player["data"]
        origin, start = route_origin(db, player)
    fields = world_fields.for_player(fields, data)
    visible = {key for key in fields if story_fields.belongs_to_story(data, key)}
    require(origin in visible and destination in visible and origin != destination,
            rule_codes.INVALID_CONNECTION, "다른 지역을 선택하세요.")
    from app.field_movement import COSTS
    options = compare(world_gear.route_fields(data, fields, COSTS), visible, origin, start, destination)
    return dict(origin=origin, position=data["position"], destination=destination, options=options,
                originProtected=bool(protected(fields[origin], start)))


@router.get("/v2/players/me/hunts")
def hunts(
    request: Request,
    after: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    token=Depends(access_token),
):
    from app.monster_profiles import profiles

    with connect() as db:
        _, selected, _ = selected_roster(db, lock_session(db, token))
        return read_hunts(db, selected["id"], after, limit, request.app.state.fields, profiles()[2])


REST_ROUTES = {"start": world_commands.REST_START, "stop": world_commands.REST_STOP}
for action, command_name in REST_ROUTES.items():
    router.add_api_route(
        "/v1/game/rest/" + action, world_handler(command_name), methods=["POST"], name=command_name
    )


class FirstAid(Command):
    batchId: str | None = Field(default=None, min_length=1, max_length=60, pattern=r"^[A-Za-z0-9_-]+$")


@router.post("/v1/game/skills/first-aid")
def aid(body: FirstAid, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.FIRST_AID)


class Exploration(Command):
    position: Cell
    resourceKind: Literal["mineral", "treasure"]


@router.post("/v1/game/skills/explore")
def explore(body: Exploration, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.EXPLORE)


@router.post("/v1/game/skills/scout")
def scout(body: Reserve, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.SCOUT)


class Costume(Command):
    costumeId: str = Field(pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$", max_length=100)


@router.post("/v2/players/me/costume")
def costume(body: Costume, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.COSTUME)


class FrontendErrorReport(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    stage: Literal["terrain-validation", "renderer-init", "asset-load", "runtime"]
    mapId: str = Field(pattern=r"^[a-z0-9-]{1,80}$")
    errorType: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9]{0,79}$")
    message: str = Field(min_length=1, max_length=500)


@router.post("/v1/client-errors", status_code=202)
def client_error(body: FrontendErrorReport, token=Depends(access_token)):
    with connect() as db:
        lock_session(db, token)
    logging.getLogger("slime.client-errors").error("프론트엔드 오류 %s", body.model_dump_json())
    return dict(accepted=True)


@router.get("/v1/achievements")
def achievements(token=Depends(access_token)):
    from app.postgres_game_achievements import definitions, skill_definitions

    with connect() as db:
        _, player, _ = selected_roster(db, lock_session(db, token))
        return dict(definitions(player["data"]), skillDefinitions=skill_definitions())


@router.get("/v2/players/me/achievements")
def progress(token=Depends(access_token)):
    from app.postgres_game_achievements import player_view

    with connect() as db:
        _, player, _ = selected_roster(db, lock_session(db, token))
        return player_view(player)


@router.get("/v1/game/substitute-hunts/catalog")
def hunting_catalog(token=Depends(access_token), policyVersion: int | None = None):
    from app.application.account_field_points import for_view
    from app.postgres_game_hunting import HUNT_COST_POLICY_VERSION, listing

    with connect() as db:
        _, player, _ = selected_roster(db, lock_session(db, token))
        catalog = listing(player["data"] | for_view(db, player), database_time(db))
        # 구 클라이언트는 단일 곱셈 불일치에도 목록 전체를 거부한다. 실행 비용은 항상 서버에서 재계산한다.
        if policyVersion != HUNT_COST_POLICY_VERSION:
            catalog["encounters"] = [entry for entry in catalog["encounters"] if entry["csp"] > 0]
        return catalog


class Substitute(Command):
    encounterId: str = Field(min_length=1, max_length=100)


@router.post("/v1/game/substitute-hunts")
def substitute(body: Substitute, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.SUBSTITUTE_HUNT)


DELIVERY_OPEN_PATH = "/v1/world/deliveries/open"
DELIVERY_SUBMIT_PATH = "/v1/world/deliveries/submit"


class DeliveryOpen(Command):
    facilityId: str = Field(min_length=1, max_length=100)


class DeliverySubmit(DeliveryOpen):
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    worldId: str = Field(min_length=1, max_length=100)
    worldSeasonId: str = Field(min_length=1, max_length=100)
    materialId: str = Field(min_length=1, max_length=100)
    preservation: Literal["normal", "intact"]


@router.post(DELIVERY_OPEN_PATH)
def delivery_open(body: DeliveryOpen, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.DELIVERY_OPEN)


@router.post(DELIVERY_SUBMIT_PATH)
def delivery_submit(body: DeliverySubmit, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.DELIVERY_SUBMIT)


GUILD_SETTINGS_PATH = "/v1/world/guild-settings"


class GuildSettings(Command):
    facilityId: str = Field(min_length=1, max_length=100)
    preferences: list[str] = Field(max_length=3)
    showTitle: bool = Field(strict=True)


@router.post(GUILD_SETTINGS_PATH)
def guild_settings(body: GuildSettings, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.GUILD_SETTINGS)


REGION_REPORT_PATH = "/v1/world/region-reports"


class RegionReport(Command):
    facilityId: str = Field(min_length=1, max_length=100)
    mapId: str = Field(min_length=1, max_length=100)


@router.post(REGION_REPORT_PATH)
def report_region(body: RegionReport, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.REGION_REPORT)


RESEARCH_REPORT_PATH = "/v1/world/research-reports"


class ResearchReport(Command):
    facilityId: str = Field(min_length=1, max_length=100)
    speciesId: str = Field(min_length=1, max_length=100)


@router.post(RESEARCH_REPORT_PATH)
def report_research(body: ResearchReport, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.RESEARCH_REPORT)


class Track(Command):
    toolInstanceId: str | None = Field(default=None, min_length=1, max_length=100)
    trackId: str = Field(pattern=r"^[a-f0-9]{64}$")
    precise: bool = Field(strict=True)


@router.post(tracking.ROUTE)
def track(body: Track, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, world_commands.TRACK)

SEASON_POINTS_PATH = "/v1/world/season-points"


@router.get(SEASON_POINTS_PATH)
def account_season_points(token=Depends(access_token)):
    from app.application import season_points

    with connect() as db:
        owner = lock_session(db, token)["user_id"]
        return season_points.history(db, owner)


INHERITANCE_PREVIEW_PATH = "/v1/world/equipment-preview"


class InheritancePreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instanceIds: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(max_length=100)


@router.post(INHERITANCE_PREVIEW_PATH)
def inheritance_preview(body: InheritancePreview, token=Depends(access_token)):
    from app.application import season_equipment
    from app.application.world_access import require_current_world
    from app.rule_errors import RuleError

    with connect() as db:
        _, player, _ = selected_roster(db, lock_session(db, token))
        require_current_world(player)
        try:
            return season_equipment.preview(db, player, body.instanceIds)
        except ValueError as exc:
            raise RuleError(rule_codes.INVALID_EQUIPMENT, "승계할 장비를 다시 확인하세요.") from exc


class InheritanceChoice(Command):
    characterId: str = Field(min_length=1, max_length=128)
    sourceSeasonId: str = Field(min_length=1, max_length=100)
    targetSeasonId: str = Field(min_length=1, max_length=100)
    instanceIds: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(max_length=3)
    skip: bool = Field(strict=True)


@router.post(inheritance_choice.PATH)
def confirm_inheritance(body: InheritanceChoice, token=Depends(access_token)):
    with connect() as db:
        session, player, _ = selected_roster(db, lock_session(db, token))
        return inheritance_choice.confirm(db, session["user_id"], player, body)


class ShopOrder(Command):
    worldId: str
    seasonId: str
    characterId: str
    costumeId: str | None
    productVersion: int = Field(strict=True, gt=0)
    price: int = Field(strict=True, gt=0)
    balance: int = Field(strict=True, ge=0)


@router.get(season_shop.PATH)
def shop_catalogue(token=Depends(access_token)):
    with connect() as db:
        session, player, _ = selected_roster(db, lock_session(db, token))
        return season_shop.catalogue(db, session["user_id"], player)


@router.post(season_shop.PATH)
def purchase_season_product(body: ShopOrder, token=Depends(access_token)):
    with connect() as db:
        session, player, _ = selected_roster(db, lock_session(db, token))
        return season_shop.purchase(db, session["user_id"], player, body)


ACCOUNT_MUSIC_VOLUME_PATH = "/v1/account/music-volume"


class AccountMusicVolume(BaseModel):
    model_config = ConfigDict(extra="forbid")
    volume: int = Field(strict=True, ge=0, le=100)


@router.get(ACCOUNT_MUSIC_VOLUME_PATH)
def read_music_volume(token=Depends(access_token)):
    with connect() as db:
        return account_music_volume(db, token)


@router.post(ACCOUNT_MUSIC_VOLUME_PATH)
def save_music_volume(body: AccountMusicVolume, token=Depends(access_token)):
    with connect() as db:
        return account_music_volume(db, token, body.volume)
