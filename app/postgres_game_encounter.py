"""필드 조우와 전투 명령을 플레이어·채널·전투 순서로 잠그고 정산한다."""
import hashlib
import random
import secrets
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game_battle_view import attach_final_action
from app.postgres_game_combat import FORMAT, clear_previous_guard, eligible, loot, player_stats, player_auto_step, start, turn
from app.postgres_game_tactics import AutomaticBattlePattern, capture_tactics
from app.postgres_game_inventory import catalog, wear_weapon
from app.postgres_game_support import deploy, settle_support
from app.postgres_game_story import finish_story_battle
from app.postgres_game_players import access_token, lock_roster, snapshot
from app.postgres_game_world import distance, point
from app.rule_errors import require
from slime_core.health_precision import read_health_hundredths, write_health_hundredths
from slime_core.player_precision import read_attribute_hundredths

router = APIRouter()


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    expectedVersion: int = Field(strict=True, ge=0)


class Ready(Command):
    reservationId: UUID


class Reserve(Command):
    monsterId: str = Field(min_length=1, max_length=80)


class Cell(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    column: int = Field(ge=0)
    row: int = Field(ge=0)


class Pattern(Command):
    pattern: AutomaticBattlePattern | None


class Loadout(Command):
    skillIds: list[str]


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["ATTACK", "GUARD", "END_TURN", "MOVE", "SURRENDER", "SKILL", "AUTO_TURN", "AUTO_PLAY", "READY"]
    enabled: bool | None = Field(default=None, strict=True)
    actionId: str | None = Field(default=None, max_length=80)
    endTurn: bool = Field(default=True, strict=True)
    battleId: UUID
    turnId: int = Field(strict=True, ge=1)
    targetId: str | None = Field(default=None, max_length=80)
    position: Cell | None = None


class Battle(Command):
    action: Action


def save_world(db, channel, world):
    world["version"] += 1
    db.execute("UPDATE game.channels SET data=%s WHERE id=%s", (Jsonb(world), channel))


def engage(db, player, field, world, monster, now, fields=None):
    require(monster and monster["state"] == "AVAILABLE" and monster["id"] in field["slots"]
            and monster.get("monsterInstanceId"), "ENCOUNTER_BUSY", "조우 가능한 몬스터가 없습니다.")
    battle = start(player, field, monster, now)
    deploy(db, player, battle, now, fields or {})
    db.execute("INSERT INTO game.battles(id,channel,data) VALUES (%s,%s,%s)",
               (battle["id"], player["channel"], Jsonb(battle)))
    save_world(db, player["channel"], world)
    return battle


def aggro(db, player, field, world, now, fields=None):
    data = player["data"]
    if not field.get("slots") or not eligible(data, field):
        return
    options = []
    for monster in world["monsters"]:
        slot = field["slots"].get(monster["id"])
        if (not slot or monster["state"] != "AVAILABLE" or monster["disposition"] != "AGGRESSIVE"
                or not monster.get("monsterInstanceId")):
            continue
        separation = distance(point(monster["position"]), point(data["position"]))
        if separation <= slot["group"].get("aggroRange", 2):
            options.append((separation, monster["id"], monster))
    if options:
        engage(db, player, field, world, min(options, key=lambda entry: entry[:2])[2], now, fields)


def grant_result(db, player, field, monster, battle, outcome, result, now):
    pid, data = player["id"], player["data"]
    db.execute("INSERT INTO game.rewards(battle,player,xp,coins) VALUES (%s,%s,0,%s)",
               (battle["id"], pid, result["coins"]))
    for unit in battle["units"]:
        if unit["side"] == "enemy" and not unit["hp"]:
            db.execute("""INSERT INTO game.hunt_ledger(player,monster_instance_id,monster_type_id,battle_id,
                spawn_id,map_id,quantity,result,created) VALUES (%s,%s,%s,%s,%s,%s,1,%s,%s)""",
                (pid, battle["id"]+":"+unit["id"], unit["appearance"], battle["id"], monster["id"],
                 battle["mapId"], outcome, now))
    from app.postgres_game_achievements import settle_battle
    settle_battle(data, pid, battle, now)
    data["coins"] += result["coins"]
    for item in result["materials"]:
        inventory = data.setdefault("materials", {})
        key = item["materialId"]
        inventory[key] = inventory.get(key, 0)+item["quantity"]
    if outcome == "SURRENDER" and read_health_hundredths(data) > 100 and secrets.randbelow(100) < 20:
        write_health_hundredths(data, 100, data["hp"])
    if outcome == "LOSE" or read_health_hundredths(data) <= 0:
        x, y = point(field["spawn"]["startPoint"])
        cell = next(((x+dx, y+dy) for dx, dy in ((0,1),(1,0),(0,-1),(-1,0))
                     if (x+dx, y+dy) in field["cells"]), None)
        require(cell, "WORLD_UNAVAILABLE", "안전 귀환 위치가 없습니다.")
        pos = dict(column=cell[0], row=cell[1])
        data.update(position=pos, lastPosition=pos, healthRecoveryPending=True, soloRecoveryAt=now)
    attach_final_action(result, battle, outcome)
    data.update(mode="FIELD", battleId=None, lastResult=result, lastResultVersion=2, healthBattleEndedAt=now)


def settle(db, player, field, world, battle, outcome, now):
    pid, data = player["id"], player["data"]
    monster = next((m for m in world["monsters"] if m["id"] == battle["monsterId"]), None)
    require(monster and monster["state"] == "ENGAGED" and monster["battleId"] == battle["id"]
            and monster["monsterInstanceId"] == battle["monsterInstanceId"],
            "ENCOUNTER_CHANGED", "전투 대상이 변경되었습니다.")
    from app.postgres_game_rewards import distribute
    result = loot(battle, outcome)
    battle["units"][0].setdefault("name",data["name"])
    distribute(db,battle,result)
    grant_result(db, player, field, monster, battle, outcome, result, now)
    battle.update(status="FINISHED", result=outcome, lootResult={pid: result}, finishedAt=now)
    from app.postgres_game_population import respawn_delay
    monster.update(state="COOLDOWN", until=now+respawn_delay(db, player["channel"], battle["respawnSeconds"], now), battleId=None, soloRespawn=True)
    save_world(db, player["channel"], world)


def perform(db, player, field, world, battle, action, now):
    from app.story_companions import restore_party
    restore_party(battle)
    data = player["data"]
    automatic = action.type == "AUTO_TURN"
    if automatic:
        require(action.turnId == battle["turnId"], "STALE_TURN", "현재 턴을 확인하세요.")
        require(action.endTurn and action.actionId is None and action.targetId is None
                and action.position is None, "INVALID_ACTION", "자동 턴은 서버가 행동을 결정합니다.")
        clear_previous_guard(battle)
    while True:
        if automatic:
            before = battle["units"][battle.get("actorIndex",0)].get("ap", 0)
            action = Action(battleId=battle["id"], turnId=battle["turnId"], endTurn=False,
                            **player_auto_step(battle))
        hero = battle["units"][battle.get("actorIndex",0)]
        outcome = turn(battle, action, data)
        if action.type == "ATTACK" or (action.type == "SKILL" and
                hero["battleSkillActions"][action.actionId]["skillId"] == "longsword_technique"):
            if wear_weapon(db, player, battle, now):
                hero["attack"], hero["defense"] = player_stats(data)
            hero["equipment"] = data.get("equipmentLoadout") or {"slots": {}}
        if not automatic or outcome or not battle.get("continuingTurn"):
            break
        require(hero["ap"] < before, "INVALID_AUTOMATION", "행동력 소모를 확인하세요.")
    return outcome


def persist_battle(db, player, field, world, battle, now, outcome):
    data = player["data"]
    if outcome:
        stop_auto(battle)
    battle["version"] += 1
    if outcome and battle.get("storySceneId"):
        finish_story_battle(data,battle,outcome,now)
    elif outcome:
        settle(db, player, field, world, battle, outcome, now)
    if outcome:
        settle_support(db, player, battle, now)
        battle.pop("spectatorMessages", None)
    db.execute("UPDATE game.battles SET data=%s WHERE id=%s", (Jsonb(battle), battle["id"]))


def publish(db, session, player, now):
    pid, data = player["id"], player["data"]
    player["head"] += 1
    data["version"] += 1
    db.execute("UPDATE game.players SET data=%s,head=head+1 WHERE id=%s", (Jsonb(data), pid))
    state = snapshot(db, session, player)
    db.execute("INSERT INTO game.events(player,epoch,seq,payload,created) VALUES (%s,%s,%s,%s,%s)",
               (pid, player["epoch"], player["head"], Jsonb(dict(state, stream="field-1")), now))
    return state


def stop_auto(battle):
    battle.pop("autoPlay", None)
    battle["units"][0]["automaticPlay"] = False


def toggle_auto(db, player, session, battle, action, now):
    hero = battle["units"][0]
    require(action.turnId == battle["turnId"], "STALE_TURN", "현재 턴을 확인하세요.")
    require(action.enabled is not None and action.endTurn and action.targetId is None
            and action.actionId is None and action.position is None, "INVALID_ACTION", "자동전투 설정을 확인하세요.")
    if not action.enabled:
        stop_auto(battle)
        return
    require(hero["hp"] and "ap" in hero, "INVALID_AUTOMATION", "행동 가능한 AP 유닛이 필요합니다.")
    lease = db.execute("""SELECT hash FROM game.tickets WHERE player=%s AND generation=%s
        AND hash LIKE 'auto:%%' AND expires>%s ORDER BY expires DESC LIMIT 1""",
        (player["id"], session["generation"], now)).fetchone()
    require(lease, "REALTIME_REQUIRED", "실시간 연결 후 자동전투를 시작하세요.")
    hero["automaticPlay"] = True
    battle["autoPlay"] = dict(connection=lease["hash"], generation=session["generation"], nextAt=now+0.45)


def execute(body, fields, token, kind):
    rid = str(body.requestId)
    # Preserve the serialized form of commands stored before AP support.
    exclude = {}
    if kind == "battle":
        exclude["action"] = {key for key, value in (("actionId", None), ("endTurn", True), ("enabled", None))
                             if getattr(body.action, key) == value}
    digest = hashlib.sha256((kind+":"+body.model_dump_json(exclude=exclude)).encode()).hexdigest()
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        pid, data = player["id"], player["data"]
        old = db.execute("SELECT hash,result FROM game.commands WHERE player=%s AND request_id=%s",
                         (pid, rid)).fetchone()
        if old:
            require(old["hash"] == digest and old["result"].get("kind") == kind,
                    "IDEMPOTENCY_CONFLICT", "다른 명령에 사용한 요청 ID입니다.")
            return old["result"]
        require(not player["active"], "PLAYER_BUSY", "기존 서버 접속을 종료하세요.")
        row = db.execute("""SELECT c.data,d.map_definition_id FROM game.channels c
            JOIN game.channel_directory d ON d.channel_id=c.id AND d.map_definition_id=c.data->>'mapDefinitionId'
            WHERE c.id=%s FOR UPDATE OF c""", (player["channel"],)).fetchone()
        field = row and fields.get(row["map_definition_id"])
        require(field and row["data"].get("status") == "OPEN", "WORLD_UNAVAILABLE", "필드를 확인하세요.")
        world = row["data"]
        now = database_time(db)
        battle = reservation_id = None
        if kind in ("ready","cancel") or (kind=="reserve" and data.get("partyId")):
            from app.postgres_game_coop import reservation
            battle, reservation_id = reservation(db,player,field,world,body,kind,now)
        elif kind in ("loadout", "pattern"):
            require(data.get("mode") in ("LOBBY", "FIELD") and not data.get("battleId"),
                    "INVALID_STATE", "전투 중에는 슬롯과 패턴을 변경할 수 없습니다.")
            require(data["version"] == body.expectedVersion, "STALE_STATE", "플레이어 버전을 확인하세요.")
            if kind == "pattern":
                if body.pattern is None:
                    data.pop("automaticPattern", None)
                else:
                    preview = {"equipment": data.get("equipmentLoadout") or {"slots": {}}}
                    capture_tactics(preview, data)
                    require(all(r.actionId is None or r.actionId in preview["battleSkillActions"]
                                for r in body.pattern.rules), "SKILL_ACTION_UNAVAILABLE",
                            "습득 레벨과 전투 슬롯을 충족한 행동만 지정하세요.")
                    data["automaticPattern"] = body.pattern.model_dump()
            else:
                index = catalog()["skillIndex"]
                ids = body.skillIds
                require(len(set(ids)) == len(ids) <= index["loadoutLimit"] and
                        all(k in index["includes"]["skills"] and k in data.get("skills", {}) for k in ids),
                        "INVALID_SKILL_LOADOUT", "보유 스킬만 슬롯 한도 내에서 중복 없이 지정하세요.")
                data["battleSkillLoadout"] = ids
        elif kind == "reserve":
            require(data.get("mode") == "FIELD" and data.get("position"), "INVALID_STATE", "필드에서 조우하세요.")
            require(data["version"] == body.expectedVersion, "STALE_STATE", "플레이어 버전을 확인하세요.")
            monster = next((m for m in world["monsters"] if m["id"] == body.monsterId), None)
            require(monster and distance(point(data["position"]), point(monster["position"])) <= 1,
                    "OUT_OF_RANGE", "인접한 몬스터를 선택하세요.")
            battle = engage(db, player, field, world, monster, now, fields)
        else:
            action = body.action
            require(data.get("mode") == "IN_BATTLE" and data.get("battleId") == str(action.battleId),
                    "NOT_FOUND", "참가 중인 전투가 없습니다.", 404)
            record = db.execute("SELECT data FROM game.battles WHERE id=%s AND channel=%s FOR UPDATE",
                                (data["battleId"], player["channel"])).fetchone()
            battle = record and record["data"]
            require(battle and battle.get("format") == FORMAT and pid in battle["participants"]
                    and battle["id"] == data["battleId"] and battle["status"] in ("ACTIVE","PREPARING")
                    and battle["mapId"] == field["name"], "INVALID_BATTLE", "지원하지 않는 전투입니다.")
            require(battle["version"] == body.expectedVersion, "STALE_STATE", "전투 버전을 확인하세요.")
            if len(battle["participants"]) > 1:
                from app.postgres_game_coop import command
                command(db, player, field, world, battle, action, now)
            elif action.type == "AUTO_PLAY":
                toggle_auto(db, player, session, battle, action, now)
                outcome = None
            else:
                require(action.enabled is None, "INVALID_ACTION", "자동전투 설정을 확인하세요.")
                require(not battle.get("autoPlay") or action.type == "SURRENDER",
                        "AUTOMATIC_PLAY_ACTIVE", "자동전투를 먼저 끄세요.")
                outcome = perform(db, player, field, world, battle, action, now)
            if len(battle["participants"]) == 1:
                persist_battle(db, player, field, world, battle, now, outcome)
        state = publish(db, session, player, now)
        result = dict(state=state, ok=True, kind=kind, requestId=rid, version=data["version"], cursor=player["head"])
        if reservation_id:
            result["reservationId"] = reservation_id
        if battle:
            result.update(battleId=battle["id"], battleVersion=battle["version"], result=battle.get("result"))
        db.execute("INSERT INTO game.commands(player,request_id,hash,result,created) VALUES (%s,%s,%s,%s,%s)",
                   (pid, rid, digest, Jsonb(result), now))
        return result


@router.post("/v1/game/encounters/ready")
def ready(body: Ready, request: Request, token=Depends(access_token)):
    return execute(body, request.app.state.fields, token, "ready")


@router.post("/v1/game/encounters/cancel")
def cancel(body: Ready, request: Request, token=Depends(access_token)):
    return execute(body, request.app.state.fields, token, "cancel")


@router.post("/v1/game/encounters/reserve")
def reserve(body: Reserve, request: Request, token=Depends(access_token)):
    return execute(body, request.app.state.fields, token, "reserve")


@router.post("/v2/players/me/automatic-pattern")
@router.post("/v1/game/battle/automatic-pattern")
def automatic_pattern(body: Pattern, request: Request, token=Depends(access_token)):
    return execute(body, request.app.state.fields, token, "pattern")


@router.post("/v1/game/battle/loadout")
def loadout(body: Loadout, request: Request, token=Depends(access_token)):
    return execute(body, request.app.state.fields, token, "loadout")


@router.post("/v1/game/battle/commands")
def battle_command(body: Battle, request: Request, token=Depends(access_token)):
    return execute(body, request.app.state.fields, token, "battle")


def respawn(world, field, now):
    changed = False
    for m in world["monsters"]:
        if not m.get("soloRespawn") or m["state"] != "COOLDOWN" or now < m["until"]:
            continue
        slot = field["slots"].get(m["id"])
        if not slot:
            continue
        group = slot["group"]
        placement = group["placement"]
        occupied = {point(other["position"]) for other in world["monsters"] if other is not m}
        if placement["type"] == "FIXED":
            pos = placement["positions"][slot["index"]].copy()
            if point(pos) in occupied:
                continue
        else:
            occupied.update(point(p) for s in field["slots"].values()
                            for p in s["group"]["placement"].get("positions", []))
            occupied.update((point(m["position"]), point(m["movement"]["origin"])))
            center = point(placement["center"])
            span = 2 if slot["encounter"]["sizeClass"] in ("large","huge") else 1
            spawn = field["spawn"]
            choices = []
            for x, y in field.get("spawn_cells",field["cells"])-occupied:
                if distance((x, y), center) > placement["radius"]:
                    continue
                left, top = min(x, field["terrain"]["columns"]-span), min(y, field["terrain"]["rows"]-span)
                if all(distance((left+i, top+j), point(spawn["startPoint"])) > spawn["safeRadius"]
                       for i in range(span) for j in range(span)):
                    choices.append((x, y))
            if not choices:
                continue
            x, y = random.choice(choices)
            pos = dict(column=x, row=y)
        m.pop("soloRespawn")
        m.update(monsterInstanceId=str(uuid4()), position=pos, state="AVAILABLE", until=0,
                 facing="row_positive", disposition=group["disposition"],
                 movement=dict(group["movement"], origin=pos.copy(), nextAt=0, turn=0))
        changed = True
    return changed


def recover_defeated(db, channel, now):
    """이번 서버에서 패배한 플레이어만 회복한다. 명령이 잠근 행은 다음 주기에 처리한다."""
    rows = db.execute("""SELECT id,data FROM game.players WHERE channel=%s AND NOT active
        AND data->>'mode'='FIELD' AND data ? 'soloRecoveryAt'
        AND data->'healthRecoveryPending'='true'::jsonb FOR UPDATE SKIP LOCKED""", (channel,)).fetchall()
    changed = False
    for row in rows:
        data = row["data"]
        minutes = int((now-data["soloRecoveryAt"])//60)
        if minutes < 1:
            continue
        body = read_attribute_hundredths(data, "body")
        maximum = 5 + body*5//100
        write_health_hundredths(data, read_health_hundredths(data)+minutes*body, maximum)
        if read_health_hundredths(data)*2 >= maximum*100:
            data["healthRecoveryPending"] = False
            del data["soloRecoveryAt"]
        else:
            data["soloRecoveryAt"] += minutes*60
        data["version"] += 1
        db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), row["id"]))
        changed = True
    return changed


class SkillLoadout(Command):
    skills: list[str]


@router.post("/v2/players/me/skill-loadout")
def skill_loadout(body: SkillLoadout, request: Request, token=Depends(access_token)):
    command = Loadout(requestId=body.requestId, expectedVersion=body.expectedVersion, skillIds=body.skills)
    return execute(command, request.app.state.fields, token, "loadout")
