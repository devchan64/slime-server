"""방문한 NPC, 플레이어 소유권과 저장 버전을 한 트랜잭션에서 검사한다."""
from app.application.world_access import require_season_action
from app.domain import game_states
from app.domain import world_season, world_guild, facility_codes, story_regions
from app.repositories import season_goals
from .main_records import MainEventProgress
from . import event_actions
from app import rule_codes
from contextlib import contextmanager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field

from app.channel_jobs import database_time
from app import postgres_game_story, story_confirmations
from app.db import connect
from app.postgres_game_achievements import prepare
from app.postgres_game_city import facilities, visit
from app.application.costumes import policy
from app.application.player_events import publish
from app.postgres_game_items import Version
from app.postgres_game_players import access_token
from app.application.player_view import snapshot
from app.application.sessions import lock_roster
from app.rule_errors import require, RuleError
from .event_actions import (
    Action, COMPLETE_EVENT,
)
from .content import NPC_DEFINITION_CATALOG, resolve_city_facility
from .guild_training import GUILD_TRAINING_DEFINITION, process_guild_training
from .main_event_catalog import localize_main_event_text
from .main_event_progress import process_main_event
from .main_event_views import project_event_journal
from .npc_event_views import project_npc_main_events
from .quest_limits import count_accepted_quests, QUEST_ACCEPTANCE_POLICY
from .refining_mission_records import read_refining_mission_records
from .timed_event_service import persist_current_timed_offers, project_timed_event_entry
from .timed_event_records import read_timed_event_records, TimedEventProgress
from .timed_event_progress import process_timed_event_action


def no_cache(response: Response):
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/v1/game", dependencies=[Depends(no_cache)])
Token = Annotated[str, Depends(access_token)]
Lang = event_actions.EventLanguage


class Event(Version):
    npcId: str = Field(pattern=r"^[a-z][a-z0-9-]*$", max_length=100)


@contextmanager
def locked(token, timed=False):
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        data = player["data"]
        if timed:
            require(data.get("playMode") == game_states.WORLD_STORY and policy()[0]["serviceStatus"] == game_states.SERIES_OPEN,
                    rule_codes.INVALID_STATE, "기간 의뢰는 오픈월드에서만 이용할 수 있습니다.", 403)
        try:
            yield db, session, player, database_time(db)
        except ValueError as exc:
            raise RuleError(rule_codes.QUEST_ACTION_REJECTED, "의뢰 조건과 위치, 의뢰 기한 및 재료를 확인하세요.") from exc


def npc_visit(db, fields, player, key):
    npc = NPC_DEFINITION_CATALOG.npcs.get(key)
    require(npc, rule_codes.QUEST_ACTION_REJECTED, "등록된 NPC를 확인하세요.", 404)
    visit(db, fields, player, npc.facilityId, facilities()[npc.facilityId]["kind"])
    return npc


def capacity(player, now):
    return dict(acceptedCount=count_accepted_quests(player["data"], player["id"], current_server_timestamp=now),
                maximumAcceptedCount=QUEST_ACCEPTANCE_POLICY.maximumAcceptedCount)


def city_names(fields, city):
    require(city in fields, rule_codes.WORLD_UNAVAILABLE, "도시 맵을 확인하세요.", 503)
    return fields[city]["worldV2"]["nameTranslations"]


@router.get("/main-events")
def journal(token: Token, includeCapacity: bool = False, language: Lang = "ko", includeStory: bool = False):
    with locked(token) as (_, _, player, now):
        rows = project_event_journal(player["data"], player["id"])
        for entry in rows:
            entry["title"] = localize_main_event_text(entry["eventId"], entry["title"], language, "title")
        page = dict(serverTime=now, playerVersion=player["data"]["version"], entries=rows,
                    **(capacity(player, now) if includeCapacity else {}))
        if includeStory:
            page["storyScenes"] = story_confirmations.journal_scenes(player["data"], postgres_game_story.release())
        return page


@router.get("/npcs/{npc}/main-events")
def main_list(npc: str, token: Token, request: Request, includeDestination: bool = False, language: Lang = "ko"):
    fields = request.app.state.fields
    with locked(token) as (db, _, player, now):
        npc_visit(db, fields, player, npc)
        result = project_npc_main_events(player["data"], player["id"], npc, now)
        for entry in result["entries"]:
            if includeDestination:
                receiver = NPC_DEFINITION_CATALOG.npcs[entry["receiverNpcId"]]
                entry["destination"] = dict(npcId=entry["receiverNpcId"], name=receiver.name,
                    cityId=receiver.cityId, facilityId=receiver.facilityId,
                    cityNameTranslations=city_names(fields, receiver.cityId))
            stage = {event_actions.EVENT_COMPLETED: "complete", event_actions.EVENT_ACCEPTED: "progress"}.get(entry["status"], "offer")
            for field, key in (("title", "title"), ("dialogue", stage)):
                entry[field] = localize_main_event_text(entry["eventId"], entry[field], language, key)
        return dict(serverTime=now, playerVersion=player["data"]["version"], **result)


@router.get("/timed-events")
def timed_journal(request: Request, token: Token, offset: int = Query(0, ge=0), language: Lang = "ko"):
    return timed_list(None, request, token, offset, language)


@router.get("/npcs/{npc}/timed-events")
def timed_list(npc: str, request: Request, token: Token, offset: int = Query(0, ge=0), language: Lang = "ko"):
    fields = request.app.state.fields
    with locked(token, True) as (db, _, player, now):
        summary = None
        if npc:
            spec = npc_visit(db, fields, player, npc)
            if world_season.allows(player["data"], now):
                persist_current_timed_offers(db, player, npc, now)
            now = database_time(db)
            summary = dict(id=npc, name=spec.name, cityId=spec.cityId, facilityId=spec.facilityId)
        data, pid = player["data"], player["id"]
        offers, progress = read_timed_event_records(data, pid)
        rows = [o for key, o in offers.items() if (key in progress or npc and o.startsAt <= now < o.endsAt
                and world_season.allows(data, now, random_offer=o.definitionSnapshot.type == event_actions.RANDOM_EVENT))
                and (npc is None or npc in (o.definitionSnapshot.giverNpcId, o.definitionSnapshot.receiverNpcId))]
        rows.sort(key=lambda o: (o.startsAt, o.offerId), reverse=True)
        end = offset + 50
        entries = [project_timed_event_entry(fields, data, pid, o, progress.get(o.offerId), now, npc, language)
                   for o in rows[offset:end]]
        return dict(serverTime=now, playerVersion=data["version"], npc=summary, entries=entries,
                    nextOffset=end if end < len(rows) else None, **capacity(player, now))


def guild_quest_award(db, player, key, row, timed, now):
    """완료 전이가 보상을 확정한 뒤 발급자 소속과 수령 당시 사본을 검사한다."""
    if not story_regions.is_world_player(player["data"]):
        return
    seasonal = False
    if timed:
        offer = TimedEventProgress.model_validate(row).offerSnapshot
        instance = offer.offerId
        definition = offer.definitionSnapshot
        seasonal = definition.type == event_actions.SEASON_EVENT
        giver = definition.giverNpcId
    elif key == GUILD_TRAINING_DEFINITION.eventId:
        # 해부 수업은 캐릭터당 한 번뿐이며 별도의 인스턴스 ID가 없다.
        instance = key
        giver = GUILD_TRAINING_DEFINITION.npcId
    else:
        main = MainEventProgress.model_validate(row)
        instance = main.instanceId
        giver = main.definitionSnapshot.giverNpcId
    facility = resolve_city_facility(NPC_DEFINITION_CATALOG.npcs[giver].facilityId)
    if facility.kind == facility_codes.GUILD:
        earned = world_guild.record_quest(player["data"], now, instance, seasonal=seasonal, city_id=facility.cityId)
        season_goals.record_guild_threshold(db, player, earned, now)


def update(key, action, body, token, fields, timed=False, language="ko"):
    with locked(token, timed) as (db, session, player, now):
        npc = npc_visit(db, fields, player, body.npcId)
        data, pid = player["data"], player["id"]
        prepare(data)
        before = data["version"]
        citizens = data.get("citizenships", [])
        if timed:
            row = process_timed_event_action(data, pid, key, body.npcId, action, now)
            progress = TimedEventProgress.model_validate(row)
            entry = project_timed_event_entry(fields, data, pid, progress.offerSnapshot, progress, now, body.npcId, language)
        else:
            if key == GUILD_TRAINING_DEFINITION.eventId:
                row = process_guild_training(data, pid, npc.facilityId, body.npcId, citizens, now,
                                       complete_training_requested=action == COMPLETE_EVENT)
            else:
                row = process_main_event(data, pid, key, body.npcId, citizens, now, complete_event_requested=action == COMPLETE_EVENT)
            entry = next(r for r in project_event_journal(data, pid) if r["eventId"] == key)
        if data["version"] != before:
            require_season_action(player, now)
            require(body.expectedVersion == before, rule_codes.STATE_CHANGED, "플레이어 버전을 확인하세요.")
            if action == COMPLETE_EVENT:
                guild_quest_award(db, player, key, row, timed, now)
            data.update(version=before, lastUserActivityAt=now)
            publish(db, session, player, now)
        return dict(entry=entry, state=snapshot(db, session, player))


@router.post("/main-events/{key}/{action}")
def main_action(key: str, action: Action, body: Event, request: Request, token: Token):
    return update(key, action, body, token, request.app.state.fields)


@router.post("/timed-events/{key}/{action}")
def timed_action(key: str, action: Action, body: Event, request: Request, token: Token, language: Lang = "ko"):
    return update(key, action, body, token, request.app.state.fields, True, language)


@router.get("/refining-missions")
def missions(request: Request, token: Token, offset: int = Query(0, ge=0)):
    with locked(token) as (_, _, player, now):
        fields = request.app.state.fields
        data = player["data"]
        records = read_refining_mission_records(data, player["id"])
        rows = sorted(records.values(), key=lambda r: (-r["acceptedAt"], r["requestId"]))
        entries = rows[offset:offset+50]
        destinations = {}
        for row in entries:
            spec = row["quote"]["definitionSnapshot"]
            receiver = NPC_DEFINITION_CATALOG.npcs[spec["receiverNpcId"]]
            destinations[row["requestId"]] = dict(refiningCityNameTranslations=city_names(fields, spec["cityId"]),
                receiverName=receiver.name, receiverCityNameTranslations=city_names(fields, receiver.cityId))
        return dict(playerVersion=data["version"], serverTime=now, entries=entries, destinations=destinations,
                    nextOffset=offset+50 if len(rows) > offset+50 else None)


@router.post("/refining-missions/{rid}/cancel")
def cancel(rid: UUID, body: Version, token: Token):
    with locked(token) as (db, session, player, now):
        data = player["data"]
        require(data["mode"] == game_states.PLAYER_FIELD and not data.get("battleId") and not player["active"],
                rule_codes.INVALID_STATE, "필드에서 임무를 취소하세요.")
        row = read_refining_mission_records(data, player["id"]).get(str(rid))
        require(row, rule_codes.QUEST_ACTION_REJECTED, "정제 임무를 찾을 수 없습니다.", 404)
        if row["status"] != event_actions.MISSION_CANCELLED:
            require(row["status"] == event_actions.MISSION_ACTIVE and now >= row["acceptedAt"], rule_codes.QUEST_ACTION_REJECTED, "진행 중인 임무를 확인하세요.")
            require(body.expectedVersion == data["version"], rule_codes.STATE_CHANGED, "플레이어 버전을 확인하세요.")
            require_season_action(player, now)
            row.update(status=event_actions.MISSION_CANCELLED, cancelledAt=now)
            data["lastUserActivityAt"] = now
            publish(db, session, player, now)
        return dict(receipt=row, state=snapshot(db, session, player))
