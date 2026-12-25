"""자체 운영 계정의 첫 시즌 캐릭터와 월드 입장 명령."""
import calendar
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
import json
import logging
from uuid import uuid4
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.channel_addresses import normalize_channel_address
from app.channel_jobs import database_time
from app.content_release import collect
from app.db import connect
from app.postgres_game_maps import safe_start_position
from app.postgres_game_encounter import Cell, Command, Reserve, publish
from app.postgres_game_inventory import catalog, history, refresh
from app.postgres_game_players import access_token, lock_session, selected_roster
from app.postgres_game_recovery import sync_town, first_aid, rest, settle
from app.postgres_game_progression import allocate, grow_skill
from app.postgres_game_points import recover, clear_capped_point_fraction, FP_MAX
from app.postgres_game_travel import admitted
from app.postgres_game_world import point
from app.postgres_game_population import channels, check_seat
from app.rule_errors import require
from slime_core.player_precision import ATTRIBUTE_PRECISION_POLICY_VERSION

router = APIRouter()
SEOUL = ZoneInfo("Asia/Seoul")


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


@lru_cache(maxsize=1)
def initial():
    profile = json.loads(collect()["deploy/initial-player.json"])
    rules = catalog()
    if (not set(profile["skills"]) <= rules["skillIndex"]["includes"]["skills"].keys()
            or not set(profile["battleSkillLoadout"]) <= profile["skills"].keys()
            or any(rules["craft"][key]["slot"] != slot for slot,key in profile["equipment"].items())):
        raise ValueError("시작 스킬과 장비를 확인하세요.")
    return profile


def daily_points(data, now):
    recover(data, now)
    if data.get("playMode") == "WORLD_STORY":
        from app.postgres_game_daily import grant_season_login
        grant_season_login(data, now)
    day = datetime.fromtimestamp(now, SEOUL).date().isoformat()
    if data["fpLoginDate"] != day:
        data["fpLoginDate"] = day
        data["fp"] = min(FP_MAX, data["fp"] + 200)
        clear_capped_point_fraction(data)
        if data["fp"] == FP_MAX:
            data["fpUpdatedAt"] = now


def create(db, pid, body, fields, now):
    profile = initial()
    name = profile["startMapId"]
    pos = profile["startPosition"]
    field = fields.get(name)
    require(body.expectedVersion == 0, "STALE_STATE", "생성 버전을 확인하세요.")
    require(field and point(pos) in field["cells"], "WORLD_UNAVAILABLE", "시작 맵을 확인하세요.")
    row = db.execute("""SELECT c.id FROM game.channels c JOIN game.channel_directory d ON d.channel_id=c.id
        WHERE d.map_definition_id=%s AND c.data->>'mapDefinitionId'=d.map_definition_id
          AND c.data->>'status'='OPEN' ORDER BY c.id LIMIT 1 FOR UPDATE OF c""", (name,)).fetchone()
    require(row, "WORLD_UNAVAILABLE", "시작 채널을 초기화하세요.")
    start = datetime.fromtimestamp(now,SEOUL)
    end = start.replace(year=start.year+1,day=min(start.day,calendar.monthrange(start.year+1,start.month)[1]))
    attrs = profile["attributes"]
    data = dict(name=body.nickname, version=0, mode="LOBBY", achievementSeasonId="initial",
                attributes=attrs, attributeGrowthBaselines=attrs, attributePrecisionPolicyVersion=ATTRIBUTE_PRECISION_POLICY_VERSION,
                attributeFractionHundredths=dict.fromkeys(attrs,0), skills=profile["skills"],
                skillGrowthBaselines=profile["skills"], battleSkillLoadout=profile["battleSkillLoadout"],
                cp=profile["cp"], cpGeneral=profile["cp"], cpSeasonal=0, cpLedger=[], sp=profile["sp"], spLedger=[],
                xp=0, coins=profile["coins"], hp=5+attrs["body"]*5, healthRecoveryPending=False,
                achievements={}, seasonalAchievements={}, seasonTransitions=[], storyProloguePending=True,
                position=pos,lastPosition=pos,lastMapId=name,fieldFacing="row_positive",battleId=None,partyId=None,
                requiresStartSpawn=True,initialSpawnPending=True,movedAt=0,
                citizenships=[dict(playerId=pid, cityId=profile["citizenshipCityId"], source="initial",
                                   startsAt=now, expiresAt=end.timestamp())])
    from app.postgres_game_costumes import policy
    costumes = policy()[1]
    key = profile["costumeId"]
    require(key == costumes["defaultCostumeId"], "INVALID_STATE", "기본 의상 설정을 확인하세요.")
    spec = costumes["costumes"][key]
    data["costumeAppearance"] = dict(costumeId=key, costumeVersion=spec["version"],
                                      designId=spec["designId"], designVersion=spec["designVersion"])
    daily_points(data,now)
    player = db.execute("""INSERT INTO game.players(id,channel,data,seen) VALUES (%s,%s,%s,%s)
        ON CONFLICT DO NOTHING RETURNING id,channel,data,active,head,epoch""",
        (pid,row["id"],Jsonb(data),now)).fetchone()
    require(player,"PLAYER_EXISTS","이 계정에는 이미 플레이어가 있습니다.")
    for slot,key in profile["equipment"].items():
        spec = catalog()["craft"][key]
        source = ("starter-longsword:" if slot=="main_hand" else f"starter-{slot}:")+pid
        item = db.execute("""INSERT INTO game.equipment_instances(id,owner_player_id,definition_id,
            definition_version,definition_snapshot,current_durability,max_durability,created_at,
            origin_contract_id,equipped_slot) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (str(uuid4()),pid,key,spec["version"],Jsonb(spec),spec["maxDurability"],spec["maxDurability"],
             now,source,slot)).fetchone()
        history(db,item,"ACQUIRED",source,now)
    refresh(db,player)
    return player


ENTER_WORLD = "enter"


def recover_tower_position(data, field):
    """기존 결계탑 중심 저장만 복구하고 정상 위치와 도시 시작점은 보존한다."""
    if field.get("town") or data.get("position") != field["spawn"]["startPoint"]:
        return
    start = data["position"]
    if (start["column"], start["row"]) not in field["cells"]:
        position = safe_start_position(field)
        data.update(position=position, lastPosition=position.copy())


def transition(db,player,kind,body,fields,now):
    data = player["data"]
    require(not player["active"] and not data.get("battleId"),"PLAYER_BUSY","전투나 기존 접속을 확인하세요.")
    require(body.expectedVersion==data["version"],"STALE_STATE","플레이어 버전을 확인하세요.")
    if kind == "substitute_hunt":
        from app.postgres_game_hunting import hunt
        return hunt(data, body.encounterId, now, str(body.requestId))
    if kind == "costume":
        from app.postgres_game_costumes import equip
        return equip(db, player, body.costumeId)
    if kind in ("explore", "scout"):
        from app.postgres_game_observation import observe
        return observe(db, player, fields, body, now, kind)
    if kind in ("rest_start", "rest_stop"):
        return rest(db, player, fields, now, kind == "rest_start")
    if kind == "first_aid":
        from app.postgres_game_observation import skill_location
        skill_location(db, player, fields)
        return first_aid(data, body.batchId)
    if kind == "allocate":
        return allocate(data, body.attribute)
    if kind == "grow_skill":
        return grow_skill(data, body.skill)
    if kind in ("away","resume"):
        require(data["mode"]==("FIELD" if kind=="away" else "AWAY") and not data.get("fieldRestStartedAt"),
                "INVALID_STATE","필드 상태를 확인하세요.")
        data["mode"]="AWAY" if kind=="away" else "FIELD"
        return
    require(data["mode"] in ("LOBBY","FIELD"),"INVALID_STATE","입장 상태를 확인하세요.")
    destination=player["channel"]
    if kind=="channel_join":
        require(data["mode"]=="FIELD" and not data.get("partyId") and not data.get("fieldRestStartedAt"),
                "INVALID_STATE","필드에서 파티와 휴식 상태를 확인하세요.")
        found=db.execute("""SELECT channel_id FROM game.channel_directory WHERE channel_id=%s OR address=%s""",
                         (body.channelId,body.address)).fetchone()
        require(found,"NOT_FOUND","채널을 확인하세요.",404)
        destination=found["channel_id"]
    rows=db.execute("""SELECT c.id,d.map_definition_id,c.data->>'status' AS status
        FROM game.channels c JOIN game.channel_directory d ON c.id=d.channel_id
        WHERE c.id=ANY(%s) AND c.data->>'mapDefinitionId'=d.map_definition_id
        ORDER BY c.id FOR UPDATE OF c""",([player["channel"],destination],)).fetchall()
    by_id={r["id"]:r for r in rows}
    require(destination in by_id and player["channel"] in by_id and by_id[destination]["status"]=="OPEN",
            "CHANNEL_CLOSED","열린 채널을 선택하세요.")
    name=by_id[destination]["map_definition_id"]
    require(name in fields and name==by_id[player["channel"]]["map_definition_id"],
            "INVALID_CONNECTION","같은 맵에서만 채널을 변경할 수 있습니다.")
    if destination!=player["channel"] or data["mode"]=="LOBBY":
        if fields[name].get("town"):
            require(admitted(player,name,now,fields),"CITY_ENTRY_PERMIT_REQUIRED","도시 입장 자격을 확인하세요.")
        check_seat(db, destination, now)
        if data["mode"]=="LOBBY" and not data.pop("initialSpawnPending",False):
            data["position"]=safe_start_position(fields[name])
        data.update(mode="FIELD",requiresStartSpawn=False,lastPosition=data["position"].copy(),lastMapId=name)
        player.update(channel=destination,head=0,epoch=player["epoch"]+1)
        db.execute("UPDATE game.players SET channel=%s,epoch=epoch+1,head=0 WHERE id=%s",(destination,player["id"]))
    if kind == ENTER_WORLD:
        recover_tower_position(data, fields[name])
    daily_points(data,now)


def execute(token,fields,body,kind):
    rid=str(body.requestId)
    digest=sha256((kind+":"+body.model_dump_json()).encode()).hexdigest()
    with connect() as db:
        session=lock_session(db,token)
        player=None
        pid=session["user_id"]
        if kind!="player":
            _,player,_=selected_roster(db,session)
            pid=player["id"]
        if kind == "substitute_hunt":
            digest = sha256(json.dumps(dict(kind=kind, **body.model_dump(mode="json")),
                                       sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        previous=db.execute("""SELECT hash,result FROM game.commands WHERE player=%s AND request_id=%s
                            UNION ALL SELECT hash,result FROM game.substitute_hunt_receipts
                            WHERE player=%s AND request_id=%s LIMIT 1""", (pid,rid,pid,rid)).fetchone()
        if previous:
            require(previous["hash"]==digest,"IDEMPOTENCY_CONFLICT","요청 ID를 확인하세요.")
            return previous["result"]
        now=database_time(db)
        details = None
        if kind=="player":
            player=create(db,pid,body,fields,now)
        else:
            settle(player, fields, now)
            details = transition(db,player,kind,body,fields,now)
            if kind in ("explore", "scout", "first_aid"):
                from app.postgres_game_achievements import prepare, record_event
                from app.postgres_game_observation import rules
                skill = (rules()[0]["rewards"][body.resourceKind]["skillId"] if kind == "explore"
                         else "scouting" if kind == "scout" else "first_aid")
                prepare(player["data"])
                record_event(player["data"], "skill_use", rid, now, current_target_identifier=skill)
        player["data"]["lastUserActivityAt"] = now
        sync_town(player["data"], fields, now)
        db.execute("UPDATE game.players SET seen=%s WHERE id=%s",(now,pid))
        state = publish(db,session,player,now)
        result=dict(state=state,ok=True,playerId=pid,version=player["data"]["version"],epoch=player["epoch"],
                    cursor=player["head"],kind=kind,requestId=rid)
        if details:
            result.update(details)
        db.execute("INSERT INTO game.commands(player,request_id,hash,result,created) VALUES (%s,%s,%s,%s,%s)",
                   (pid,rid,digest,Jsonb(result),now))
        return result


@router.post("/v2/players/me")
def new_player(body:Create, request:Request, token=Depends(access_token)):
    return execute(token,request.app.state.fields,body,"player")


@router.get("/v1/channels")
def listing(token=Depends(access_token)):
    with connect() as db:
        lock_session(db,token)
        return channels(db,database_time(db))


@router.post("/v1/channels/joins")
def join(body:Join, request:Request, token=Depends(access_token)):
    return execute(token,request.app.state.fields,body,"channel_join")


def world_handler(kind):
    def handle(body:Command, request:Request, token=Depends(access_token)):
        return execute(token,request.app.state.fields,body,kind)
    return handle


for name in (ENTER_WORLD,"away","resume"):
    router.add_api_route("/v1/world/"+name,world_handler(name),methods=["POST"],name=name)


def presence(token, activity, fields):
    with connect() as db:
        session,player,_=selected_roster(db,lock_session(db,token))
        return update_presence(db, session, player, activity, fields)


def update_presence(db, session, player, activity, fields):
    now=database_time(db)
    require(not player["active"],"PLAYER_BUSY","기존 접속을 종료하세요.")
    changed = settle(player, fields, now)
    if sync_town(player["data"], fields, now) or changed:
        publish(db, session, player, now)
    if activity:
        db.execute("""UPDATE game.players SET seen=%s,data=jsonb_set(data,'{lastUserActivityAt}',%s)
            WHERE id=%s""",(now,Jsonb(now),player["id"]))
        return dict(ok=True)
    db.execute("UPDATE game.players SET seen=%s WHERE id=%s",(now,player["id"]))
    return dict(epoch=player["epoch"],cursor=player["head"])


@router.post("/v1/sessions/heartbeat")
def heartbeat(request: Request, token=Depends(access_token)):
    return presence(token,False,request.app.state.fields)


@router.post("/v1/sessions/activity")
def activity(request: Request, token=Depends(access_token)):
    return presence(token,True,request.app.state.fields)


class Allocate(Command):
    attribute: str


class GrowSkill(Command):
    skill: str = Field(pattern=r"^[a-z][a-z0-9_]*$", min_length=1, max_length=100)


@router.post("/v2/players/me/attributes")
def attributes(request: Request, body: Allocate, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, "allocate")


@router.post("/v2/players/me/skills")
def skills(request: Request, body: GrowSkill, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, "grow_skill")


@router.get("/v2/players/me/automatic-pattern")
def pattern(token=Depends(access_token)):
    with connect() as db:
        _, player, _ = selected_roster(db, lock_session(db, token))
        data = player["data"]
        return dict(playerVersion=data["version"], pattern=data.get("automaticPattern"))


def world_catalog(token, fields, version):
    with connect() as db:
        lock_session(db, token)
    require(fields, "WORLD_UNAVAILABLE", "맵을 초기화하세요.", 503)
    return dict(version=version + 1, maps=[field[f"worldV{version}"] for field in fields.values()])


@router.get("/v1/maps/world")
def world_v1(request: Request, token=Depends(access_token)):
    return world_catalog(token, request.app.state.fields, 1)


@router.get("/v2/maps/world")
def world_v2(request: Request, token=Depends(access_token)):
    return world_catalog(token, request.app.state.fields, 2)


@router.get("/v2/players/me/hunts")
def hunts(request: Request, after: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
          token=Depends(access_token)):
    from app.postgres_game_monsters import profiles

    with connect() as db:
        _, selected, _ = selected_roster(db, lock_session(db, token))
        return read_hunts(db, selected["id"], after, limit, request.app.state.fields, profiles()[2])


def read_hunts(c, player, after, limit, fields, species):
    rows = c.execute("""SELECT id, monster_instance_id AS "monsterInstanceId",
        monster_type_id AS "monsterTypeId", battle_id AS "battleId",
        spawn_id AS "spawnId", map_id AS "mapId", quantity, result, created AS "createdAt"
        FROM game.hunt_ledger WHERE player=%s AND id>%s ORDER BY id LIMIT %s""",
        (player, after, limit + 1)).fetchall()
    totals = c.execute("""SELECT monster_type_id AS "monsterTypeId", sum(quantity) AS quantity
        FROM game.hunt_ledger WHERE player=%s GROUP BY monster_type_id ORDER BY monster_type_id""",
        (player,)).fetchall()
    current_monster_names = {}
    for current_species_total in totals:
        current_species_identifier = current_species_total['monsterTypeId']
        current_species_definition = species[current_species_identifier]
        current_monster_names[current_species_identifier] = dict(ko=current_species_definition['name'], en=current_species_definition['englishName'])
    current_map_names = {current_hunt_entry['mapId']: fields[current_hunt_entry["mapId"]]["worldV2"]["nameTranslations"]
                         for current_hunt_entry in rows[:limit]}
    return dict(entries=rows[:limit], totals=totals, monsterNames=current_monster_names, mapNames=current_map_names,
                nextCursor=rows[limit - 1]["id"] if len(rows) > limit else None)


for action in ("start", "stop"):
    router.add_api_route("/v1/game/rest/" + action, world_handler("rest_" + action),
                         methods=["POST"], name="rest_" + action)


class FirstAid(Command):
    batchId: str | None = Field(default=None, min_length=1, max_length=60, pattern=r"^[A-Za-z0-9_-]+$")


@router.post("/v1/game/skills/first-aid")
def aid(body: FirstAid, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, "first_aid")


class Exploration(Command):
    position: Cell
    resourceKind: Literal["mineral", "treasure"]


@router.post("/v1/game/skills/explore")
def explore(body: Exploration, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, "explore")


@router.post("/v1/game/skills/scout")
def scout(body: Reserve, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, "scout")


class Costume(Command):
    costumeId: str = Field(pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$", max_length=100)


@router.post("/v2/players/me/costume")
def costume(body: Costume, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, "costume")


class FrontendErrorReport(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    stage: Literal['terrain-validation', 'renderer-init', 'asset-load', 'runtime']
    mapId: str = Field(pattern=r'^[a-z0-9-]{1,80}$')
    errorType: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9]{0,79}$')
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
def hunting_catalog(token=Depends(access_token)):
    from app.postgres_game_hunting import listing
    with connect() as db:
        _, player, _ = selected_roster(db, lock_session(db, token))
        return listing(player["data"], database_time(db))


class Substitute(Command):
    encounterId: str = Field(min_length=1, max_length=100)


@router.post("/v1/game/substitute-hunts")
def substitute(body: Substitute, request: Request, token=Depends(access_token)):
    return execute(token, request.app.state.fields, body, "substitute_hunt")
