"""전투 시작·행동·정산 절차. 호출자가 플레이어와 채널 잠금 및 커밋을 책임진다."""

import random
import secrets
from uuid import uuid4

from psycopg.types.json import Jsonb

from app import rule_codes
from app.battle_commands import Action
from app.postgres_game_battle_view import attach_final_action
from app.postgres_game_combat import (
    clear_previous_guard,
    eligible,
    loot,
    player_auto_step,
    player_stats,
    start,
    turn,
)
from app.postgres_game_inventory import wear_weapon
from app.postgres_game_maps import safe_start_position
from app.postgres_game_story import finish_story_battle
from app.postgres_game_support import deploy, settle_support
from app.postgres_game_world import distance, point
from app.rule_errors import require
from slime_core import game_states
from slime_core.health_precision import read_health_hundredths, write_health_hundredths
from slime_core.player import advance_version
from slime_core.player_precision import read_attribute_hundredths
from slime_core.rewards import COINS, apply_currency_reward
from slime_core.vitality import maximum_health, reached_recovery_threshold


def save_world(db, channel, world):
    world["version"] += 1
    db.execute("UPDATE game.channels SET data=%s WHERE id=%s", (Jsonb(world), channel))


def engage(db, player, field, world, monster, now, fields=None):
    require(
        monster
        and monster["state"] == game_states.MONSTER_AVAILABLE
        and monster["id"] in field["slots"]
        and monster.get("monsterInstanceId"),
        rule_codes.ENCOUNTER_BUSY,
        "조우 가능한 몬스터가 없습니다.",
    )
    battle = start(player, field, monster, now)
    deploy(db, player, battle, now, fields or {})
    db.execute(
        "INSERT INTO game.battles(id,channel,data) VALUES (%s,%s,%s)",
        (battle["id"], player["channel"], Jsonb(battle)),
    )
    save_world(db, player["channel"], world)
    return battle


def aggro(db, player, field, world, now, fields=None):
    data = player["data"]
    if not field.get("slots") or not eligible(data, field):
        return
    options = []
    for monster in world["monsters"]:
        slot = field["slots"].get(monster["id"])
        if (
            not slot
            or monster["state"] != game_states.MONSTER_AVAILABLE
            or monster["disposition"] != game_states.MONSTER_AGGRESSIVE
            or not monster.get("monsterInstanceId")
        ):
            continue
        separation = distance(point(monster["position"]), point(data["position"]))
        if separation <= slot["group"].get("aggroRange", 2):
            options.append((separation, monster["id"], monster))
    if options:
        engage(db, player, field, world, min(options, key=lambda entry: entry[:2])[2], now, fields)


def grant_result(db, player, field, monster, battle, outcome, result, now):
    pid, data = player["id"], player["data"]
    db.execute(
        "INSERT INTO game.rewards(battle,player,xp,coins) VALUES (%s,%s,0,%s)",
        (battle["id"], pid, result["coins"]),
    )
    for unit in battle["units"]:
        if unit["side"] == "enemy" and not unit["hp"]:
            db.execute(
                """INSERT INTO game.hunt_ledger(player,monster_instance_id,monster_type_id,battle_id,
                spawn_id,map_id,quantity,result,created) VALUES (%s,%s,%s,%s,%s,%s,1,%s,%s)""",
                (
                    pid,
                    battle["id"] + ":" + unit["id"],
                    unit["appearance"],
                    battle["id"],
                    monster["id"],
                    battle["mapId"],
                    outcome,
                    now,
                ),
            )
    from app.postgres_game_achievements import settle_battle

    settle_battle(data, pid, battle, now)
    data[COINS] = apply_currency_reward(data[COINS], result["coins"])
    for item in result["materials"]:
        inventory = data.setdefault("materials", {})
        key = item["materialId"]
        inventory[key] = inventory.get(key, 0) + item["quantity"]
    if (
        outcome == game_states.BATTLE_SURRENDER
        and read_health_hundredths(data) > 100
        and secrets.randbelow(100) < 20
    ):
        write_health_hundredths(data, 100, data["hp"])
    if outcome == game_states.BATTLE_LOSS or read_health_hundredths(data) <= 0:
        pos = safe_start_position(field)
        data.update(position=pos, lastPosition=pos, healthRecoveryPending=True, soloRecoveryAt=now)
    attach_final_action(result, battle, outcome)
    data.update(
        mode=game_states.PLAYER_FIELD,
        battleId=None,
        lastResult=result,
        lastResultVersion=2,
        healthBattleEndedAt=now,
    )


def settle(db, player, field, world, battle, outcome, now):
    pid, data = player["id"], player["data"]
    monster = next((m for m in world["monsters"] if m["id"] == battle["monsterId"]), None)
    require(
        monster
        and monster["state"] == game_states.MONSTER_ENGAGED
        and monster["battleId"] == battle["id"]
        and monster["monsterInstanceId"] == battle["monsterInstanceId"],
        rule_codes.ENCOUNTER_CHANGED,
        "전투 대상이 변경되었습니다.",
    )
    from app.application.party_rewards import distribute

    result = loot(battle, outcome)
    battle["units"][0].setdefault("name", data["name"])
    distribute(db, battle, result)
    grant_result(db, player, field, monster, battle, outcome, result, now)
    battle.update(
        status=game_states.BATTLE_FINISHED, result=outcome, lootResult={pid: result}, finishedAt=now
    )
    from app.postgres_game_population import respawn_delay

    monster.update(
        state=game_states.MONSTER_COOLDOWN,
        until=now + respawn_delay(db, player["channel"], battle["respawnSeconds"], now),
        battleId=None,
        soloRespawn=True,
    )
    save_world(db, player["channel"], world)


def perform(db, player, field, world, battle, action, now):
    from app.story_companions import restore_party

    restore_party(battle)
    data = player["data"]
    automatic = action.type == game_states.ACTION_AUTO_TURN
    if automatic:
        require(action.turnId == battle["turnId"], rule_codes.STALE_TURN, "현재 턴을 확인하세요.")
        require(
            action.endTurn
            and action.actionId is None
            and action.targetId is None
            and action.position is None,
            rule_codes.INVALID_ACTION,
            "자동 턴은 서버가 행동을 결정합니다.",
        )
        clear_previous_guard(battle)
    while True:
        if automatic:
            before = battle["units"][battle.get("actorIndex", 0)].get("ap", 0)
            action = Action(
                battleId=battle["id"], turnId=battle["turnId"], endTurn=False, **player_auto_step(battle)
            )
        hero = battle["units"][battle.get("actorIndex", 0)]
        outcome = turn(battle, action, data)
        if action.type == game_states.ACTION_ATTACK or (
            action.type == game_states.ACTION_SKILL
            and hero["battleSkillActions"][action.actionId]["skillId"] == "longsword_technique"
        ):
            if wear_weapon(db, player, battle, now):
                hero["attack"], hero["defense"] = player_stats(data)
            hero["equipment"] = data.get("equipmentLoadout") or {"slots": {}}
        if not automatic or outcome or not battle.get("continuingTurn"):
            break
        require(hero["ap"] < before, rule_codes.INVALID_AUTOMATION, "행동력 소모를 확인하세요.")
    return outcome


def persist_battle(db, player, field, world, battle, now, outcome):
    data = player["data"]
    if outcome:
        stop_auto(battle)
    battle["version"] += 1
    if outcome and battle.get("storySceneId"):
        finish_story_battle(data, battle, outcome, now)
    elif outcome:
        settle(db, player, field, world, battle, outcome, now)
    if outcome:
        settle_support(db, player, battle, now)
        battle.pop("spectatorMessages", None)
    db.execute("UPDATE game.battles SET data=%s WHERE id=%s", (Jsonb(battle), battle["id"]))


def stop_auto(battle):
    battle.pop("autoPlay", None)
    battle["units"][0]["automaticPlay"] = False


def toggle_auto(db, player, session, battle, action, now):
    hero = battle["units"][0]
    require(action.turnId == battle["turnId"], rule_codes.STALE_TURN, "현재 턴을 확인하세요.")
    require(
        action.enabled is not None
        and action.endTurn
        and action.targetId is None
        and action.actionId is None
        and action.position is None,
        rule_codes.INVALID_ACTION,
        "자동전투 설정을 확인하세요.",
    )
    if not action.enabled:
        stop_auto(battle)
        return
    require(hero["hp"] and "ap" in hero, rule_codes.INVALID_AUTOMATION, "행동 가능한 AP 유닛이 필요합니다.")
    lease = db.execute(
        """SELECT hash FROM game.tickets WHERE player=%s AND generation=%s
        AND hash LIKE 'auto:%%' AND expires>%s ORDER BY expires DESC LIMIT 1""",
        (player["id"], session["generation"], now),
    ).fetchone()
    require(lease, rule_codes.REALTIME_REQUIRED, "실시간 연결 후 자동전투를 시작하세요.")
    hero["automaticPlay"] = True
    battle["autoPlay"] = dict(connection=lease["hash"], generation=session["generation"], nextAt=now + 0.45)


def respawn(world, field, now):
    changed = False
    for m in world["monsters"]:
        if not m.get("soloRespawn") or m["state"] != game_states.MONSTER_COOLDOWN or now < m["until"]:
            continue
        slot = field["slots"].get(m["id"])
        if not slot:
            continue
        group = slot["group"]
        placement = group["placement"]
        occupied = {point(other["position"]) for other in world["monsters"] if other is not m}
        if placement["type"] == game_states.PLACEMENT_FIXED:
            pos = placement["positions"][slot["index"]].copy()
            if point(pos) in occupied:
                continue
        else:
            occupied.update(
                point(p)
                for s in field["slots"].values()
                for p in s["group"]["placement"].get("positions", [])
            )
            occupied.update((point(m["position"]), point(m["movement"]["origin"])))
            center = point(placement["center"])
            span = 2 if slot["encounter"]["sizeClass"] in ("large", "huge") else 1
            spawn = field["spawn"]
            choices = []
            for x, y in field.get("spawn_cells", field["cells"]) - occupied:
                if distance((x, y), center) > placement["radius"]:
                    continue
                left, top = (
                    min(x, field["terrain"]["columns"] - span),
                    min(y, field["terrain"]["rows"] - span),
                )
                if all(
                    distance((left + i, top + j), point(spawn["startPoint"])) > spawn["safeRadius"]
                    for i in range(span)
                    for j in range(span)
                ):
                    choices.append((x, y))
            if not choices:
                continue
            x, y = random.choice(choices)
            pos = dict(column=x, row=y)
        m.pop("soloRespawn")
        m.update(
            monsterInstanceId=str(uuid4()),
            position=pos,
            state=game_states.MONSTER_AVAILABLE,
            until=0,
            facing="row_positive",
            disposition=group["disposition"],
            movement=dict(group["movement"], origin=pos.copy(), nextAt=0, turn=0),
        )
        changed = True
    return changed


def recover_defeated(db, channel, now):
    """이번 서버에서 패배한 플레이어만 회복한다. 명령이 잠근 행은 다음 주기에 처리한다."""
    rows = db.execute(
        """SELECT id,data FROM game.players WHERE channel=%s AND NOT active
        AND data->>'mode'='FIELD' AND data ? 'soloRecoveryAt'
        AND data->'healthRecoveryPending'='true'::jsonb FOR UPDATE SKIP LOCKED""",
        (channel,),
    ).fetchall()
    changed = False
    for row in rows:
        data = row["data"]
        minutes = int((now - data["soloRecoveryAt"]) // 60)
        if minutes < 1:
            continue
        body = read_attribute_hundredths(data, "body")
        maximum = maximum_health(body)
        write_health_hundredths(data, read_health_hundredths(data) + minutes * body, maximum)
        if reached_recovery_threshold(data, maximum):
            data["healthRecoveryPending"] = False
            del data["soloRecoveryAt"]
        else:
            data["soloRecoveryAt"] += minutes * 60
        advance_version(data)
        db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), row["id"]))
        changed = True
    return changed
