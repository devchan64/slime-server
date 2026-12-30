"""기존 플레이어를 자체 운영 세션에 연결한다. 기존 월드의 실행 상태는 변경하지 않는다."""

from typing import Literal
from uuid import uuid4
from types import SimpleNamespace
from fastapi import Request
from app.domain import story_regions, game_states, world_channels
from app.channel_jobs import database_time
from app import trace_story

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, ConfigDict, Field

from app import rule_codes
from app.application import characters, world_points, world_equipment
from app.application.costumes import world_qualification
from app.application.player_view import material_label as material_label
from app.application.player_view import report_loot as report_loot
from app.application.player_view import report_materials as report_materials
from app.application.player_view import snapshot as snapshot
from app.application.sessions import live_session as live_session
from app.application.sessions import lock_roster as lock_roster
from app.application.sessions import lock_session as lock_session
from app.application.sessions import selected_roster as selected_roster
from app.application.sessions import switch_selection as switch_selection
from app.db import connect
from app.postgres_auth_api import bearer
from app.rule_errors import require

router = APIRouter()
WORLD_SLOT = characters.WORLD_SLOT
WORLD_CHOICE = "open_world"


def access_token(authorization: str = Header(default="")):
    return bearer(authorization)


@router.get("/v1/auth/me")
def me(token=Depends(access_token)):
    with connect() as db:
        return characters.me(db, token)


@router.get("/v2/players/me")
def profile(token=Depends(access_token)):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        return dict(ok=True, playerId=player["id"], nickname=player["data"]["name"])


def creation_season_active(series, now):
    from app.domain import world_season

    try:
        return world_season.active(series, now)
    except ValueError:
        return False


def transition_pending(data, series):
    """시즌 전환이 끝나기 전이거나 저장 일정이 유효하지 않으면 선택 세대를 유지한다."""
    from app.domain import world_season

    try:
        if any(data.get(key) != value for key, value in world_channels.scope(series).items()):
            return True
        return world_season.schedule(data) != world_season.schedule(series)
    except ValueError:
        return True


def roster_access(row):
    from app.application.costumes import policy

    access = world_qualification(row)
    data = row["data"]
    if data.get(story_regions.OPEN_WORLD) and access["unlocked"] and transition_pending(data, policy()[0]):
        access.update(unlocked=False, transitionPending=True, equipmentPending=world_equipment.definition() is None)
    return access


def world_creation_status(db, current):
    """신규 생성 조건만 안내한다. 이미 보유한 캐릭터의 선택과 삭제에는 적용하지 않는다."""
    from app.application.costumes import policy

    if current["open_world_player_id"]:
        return None
    series = policy()[0]
    if series["serviceStatus"] != game_states.SERIES_OPEN:
        return None
    active = creation_season_active(series, database_time(db))
    return dict(seasonActive=active, equipmentReady=active and world_equipment.definition() is not None)


def roster_world_season(db):
    """캐릭터 생성 전에도 공개된 시즌 일정을 보여 준다. 준비 중인 일정은 노출하지 않는다."""
    from app.application.costumes import policy
    from app.domain import world_season
    from app.repositories import world_seasons

    series = policy()[0]
    if series["serviceStatus"] != game_states.SERIES_OPEN:
        return None
    try:
        schedule = world_season.schedule(series)
        identity = {**series, **world_channels.scope(series)}
    except ValueError:
        return None
    schedule.update(world_seasons.public_number(db, identity))
    return schedule


@router.get("/v2/players/me/story-characters")
def roster(token=Depends(access_token)):
    with connect() as db:
        session, current, rows = lock_roster(db, token)
        return dict(
            playerId=current["id"],
            generation=session["generation"],
            worldCreation=world_creation_status(db, current),
            worldSeason=roster_world_season(db),
            unplayedWorldCharacters=[
                dict(seasonId=season, created=False, name=None,
                     worldSeries=world_qualification(dict(data=dict(achievementSeasonId=season))))
                for season in story_regions.EXTRA_STORIES
                if not any(r["data"].get("achievementSeasonId") == season for r in rows)
            ],
            characters=[
                dict(
                    characterId=r["id"],
                    seasonId=WORLD_CHOICE
                    if r["data"].get("openWorldOnly")
                    else r["data"]["achievementSeasonId"],
                    name=r["data"]["name"],
                    selected=r == current,
                    created=True,
                    worldBound=r["open_world_player_id"] == r["id"],
                    dedicated=bool(r["data"].get(story_regions.OPEN_WORLD)),
                    worldSeries=roster_access(r),
                )
                for r in rows
            ],
        )


class Selection(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    fromPlayerId: str
    generation: int = Field(gt=0)
    seasonId: str
    mode: Literal["SEASON", "WORLD_STORY"]
    nickname: str | None = Field(default=None, min_length=1, max_length=20)


@router.post("/v2/players/me/story-characters")
def select(body: Selection, request: Request, token=Depends(access_token)):
    with connect() as db:
        session, current, rows = lock_roster(db, token)
        require(
            body.fromPlayerId == current["id"] and body.generation == session["generation"],
            rule_codes.SESSION_EXPIRED,
            "선택한 플레이어가 변경되었습니다.",
            409,
        )
        if body.mode == game_states.WORLD_STORY:
            target = select_world_character(db, session, current, rows, body, request)
            return dict(user_id=target["id"], generation=session["generation"])
        if body.seasonId in story_regions.EXTRA_STORIES:
            from app.application.costumes import unlocks_character_stories

            garam = next((row for row in rows if row["id"] == session["user_id"]), None)
            require(unlocks_character_stories(garam), rule_codes.STORY_LOCKED, "가람편을 먼저 완료하세요.", 403)
        target = select_owned_character(db, session, current, rows, body, request)
        return dict(user_id=target["id"], generation=session["generation"])


def select_world_character(db, session, current, rows, body, request):
    """명단 잠금 안에서 소유와 자격을 재검사한다. 생성·계정 연결·선택은 함께 롤백된다."""
    from app.application.world_entry import create
    from app.application.costumes import policy

    require(policy()[0]["serviceStatus"] == game_states.SERIES_OPEN,
            rule_codes.WORLD_SERIES_PREPARING, "오픈월드는 준비 중입니다.", 403)
    require(not current["active"] and not current["data"].get("battleId")
            and not current["data"].get("partyId") and story_regions.REGION_REVIEW not in current["data"],
            rule_codes.PLAYER_BUSY, "접속과 파티, 전투를 종료하세요.")
    owner = session["user_id"]
    bound = current["open_world_player_id"]
    if bound:
        target = next((r for r in rows if r["id"] == bound and r["season_id"] == WORLD_SLOT), None)
        require(target and body.seasonId == WORLD_CHOICE and body.nickname is None,
                rule_codes.STATE_CHANGED, "기존 전용 캐릭터를 선택하세요.", 409)
        require(not transition_pending(target["data"], policy()[0]), rule_codes.WORLD_SEASON_CLOSED,
                "시즌 전환이 끝나면 캐릭터 목록을 다시 불러오세요.", 409)
        require(not target["active"], rule_codes.PLAYER_BUSY, "기존 접속을 종료하세요.")
    else:
        source = next((r for r in rows if not r["data"].get(story_regions.OPEN_WORLD)
                       and r["data"]["achievementSeasonId"] == body.seasonId), None)
        if not source and body.seasonId in story_regions.EXTRA_STORIES:
            source = dict(data=dict(achievementSeasonId=body.seasonId))
        access = world_qualification(source) if source else None
        require(access and access["unlocked"],
                rule_codes.WORLD_SERIES_LOCKED, "선택한 캐릭터를 확인하세요.", 403)
        require(body.nickname and body.nickname.strip() and body.nickname.isprintable(),
                rule_codes.PLAYER_REQUIRED, "전용 캐릭터 이름을 입력하세요.")
        creation = SimpleNamespace(nickname=body.nickname.strip(), expectedVersion=0,
                                   source_story=body.seasonId, starting_points=access[world_points.POINTS])
        now = database_time(db)
        require(creation_season_active(policy()[0], now), rule_codes.WORLD_SEASON_CLOSED, "전용 캐릭터를 생성할 수 있는 시즌이 아닙니다.", 409)
        target = create(db, str(uuid4()), creation, request.app.state.fields, now,
                        account_primary=False, dedicated=True)
        characters.bind_world_character(db, owner, target)
    if target["id"] != current["id"]:
        switch_selection(db, session, target)
    return target


def select_owned_character(db, session, current, rows, body, request):
    """호출자가 잠근 본인 명단과 해금 권한을 확인한 뒤에만 생성·전환한다."""
    matches = [
        r
        for r in rows
        if not r["data"].get("openWorldOnly") and r["data"]["achievementSeasonId"] == body.seasonId
    ]
    if not matches and body.seasonId in story_regions.EXTRA_STORIES:
        from app.application.world_entry import create

        require(body.nickname and body.nickname.strip() and body.nickname.isprintable(),
                rule_codes.PLAYER_REQUIRED, "캐릭터 별명을 입력하세요.")
        require(not current["active"] and not current["data"].get("battleId")
                and not current["data"].get("partyId") and not current["data"].get("openWorldOnly")
                and story_regions.REGION_REVIEW not in current["data"],
                rule_codes.PLAYER_BUSY, "접속과 파티, 지역 검수를 끝낸 뒤 생성하세요.")
        pid = str(uuid4())
        creation = SimpleNamespace(nickname=body.nickname.strip(), expectedVersion=0)
        start = dict(trace=body.seasonId == story_regions.TRACE, saenyeok=body.seasonId == story_regions.SAENYEOK)
        if body.seasonId == story_regions.FEINN:
            start = dict(field_book=story_regions.FEINN)
        target = create(db, pid, creation, request.app.state.fields, database_time(db),
                        account_primary=False, **start)
        characters.register_story_character(db, session["user_id"], body.seasonId, target)
        target["season_id"] = body.seasonId
        matches.append(target)
    else:
        require(body.nickname is None, rule_codes.INVALID_STATE, "기존 캐릭터를 선택하세요.")
    require(len(matches) == 1, rule_codes.PLAYER_REQUIRED, "선택 가능한 기존 시즌 플레이어가 없습니다.")
    target = matches[0]
    if target != current:
        require(
            not current["data"].get("battleId") and not target["data"].get("battleId")
            and story_regions.REGION_REVIEW not in current["data"],
            rule_codes.PLAYER_BUSY,
            "전투를 마친 뒤 캐릭터를 변경하세요.",
        )
        require(
            not current["active"] and not target["active"] and not current["data"].get("partyId"),
            rule_codes.PLAYER_BUSY,
            "기존 월드 세션이 종료된 뒤 시즌을 변경하세요.",
        )
        switch_selection(db, session, target)
    return target


@router.get("/v1/game/state")
def state(token=Depends(access_token)):
    """현재 캐릭터가 속한 채널의 읽기 전용 상태만 제공한다."""
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        return snapshot(db, session, player)


class WorldDeletion(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    fromPlayerId: str = Field(min_length=1, max_length=128)
    generation: int = Field(gt=0)
    characterId: str = Field(min_length=1, max_length=128)
    confirmation: str = Field(min_length=1, max_length=20)


@router.post("/v2/players/me/story-characters/open-world/delete")
def delete_world_character(body: WorldDeletion, token=Depends(access_token)):

    with connect() as db:
        return characters.delete_world_character(db, body, token)
