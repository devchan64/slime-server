"""전투 시작·행동·정산 절차. 호출자가 플레이어와 채널 잠금 및 커밋을 책임진다."""

from app.domain import world_gear
from app.domain import raw_stock, world_drops, world_mutations
from app.battle_settlement_random import ESCAPE_HEALTH, settlement_draw
from app.combat_stats import LONGSWORD_TECHNIQUE
import random
import secrets
from uuid import uuid4

from psycopg.types.json import Jsonb

from app import escort_ai, rule_codes, story_first_hunt, world_mutation_spawn
from app.application import account_field_points, season_equipment
from app.battle_commands import Action
from app.postgres_game_battle_view import attach_final_action
from app.postgres_game_combat import (
    ACTOR_INDEX,
    BATTLE_STATUS,
    TURN_ID,
    charge_turn,
    ENEMY_SIDE,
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
from slime_engine.facing import DEFAULT_FACING
from slime_engine.geometry import point
from app.domain.field_encounter import DISPOSITION, FIELD_SLOTS, GROUP, MONSTERS, STATE, aggressive_monster, can_engage
from app.rule_errors import require
from app.domain import swordplay as sword
from app.domain import game_states, story_regions
from app.repositories import season_goals
from app.domain.season_goals import Goal
from app.domain import spawn_policy
from app.domain.spawn_count import PLACEMENT, PLACEMENT_TYPE, roll_spawn_count
from app.domain.battle_footprint import ID, POSITION, SIZE
from app.domain.field_terrain import TERRAIN, ROAD_BUFFER, monster_spawn_cells
from slime_engine.field_spawn import spawn_candidates
from app.domain.battle_stats import BASIC_ATTACK_AVAILABLE, CATEGORY, HP, LONGSWORD, MAIN_HAND, SLOTS, EQUIPMENT
from app.domain.health_precision import HEALTH_POINT_FRACTION_SCALE, read_health_hundredths, write_health_hundredths
from app.domain.player import DATA, advance_version
from slime_engine.recovery import recovery_window
from app.domain.rewards import COINS, apply_currency_reward
from app.player_rest import BATTLE_ID, MAP_ID, SETTLED_AT, settle as settle_field_rest
from app.domain.vitality import SOLO_RECOVERY_AT, SPAWN, recover_offline_health


WORLD_ACTORS = world_drops.ACTORS
DIRECT_ACTIONS = frozenset((game_states.ACTION_ATTACK, game_states.ACTION_MOVE, game_states.ACTION_SKILL, escort_ai.GUARD))


def remember_world_actor(data, battle, pid, action_type, hero=None):
    """서버가 수행한 이동·공격·방어·스킬만 인정한다. 준비, 턴 넘김과 대여 동료의 행동은 제외한다."""
    if action_type not in DIRECT_ACTIONS or not story_regions.is_world_player(data):
        return
    actors = battle.setdefault(WORLD_ACTORS, [])
    if pid not in actors:
        actors.append(pid)
    if hero is not None:
        season_equipment.capture(battle, pid, hero)


def save_world(db, channel, world):
    world["version"] += 1
    db.execute("UPDATE game.channels SET data=%s WHERE id=%s", (Jsonb(world), channel))


def charge_leader_turn(db, leader, battle, now):
    """진행자가 아닌 참가자의 요청으로 턴이 열려도 진행자 계정과 전투를 함께 정산한다."""
    if battle.get(ACTOR_INDEX, 0) != 0:
        return
    require(account_field_points.lock_battle_account(db, leader), rule_codes.PARTY_LOCKED,
            "진행자 계정 상태가 변경 중입니다. 다시 시도하세요.")
    with account_field_points.for_command(db, leader):
        charge_turn(battle, leader, now)


def engage(db, player, field, world, monster, now, fields=None):
    require(
        can_engage(monster, field),
        rule_codes.ENCOUNTER_BUSY,
        "조우 가능한 몬스터가 없습니다.",
    )
    battle = start(player, field, monster, now)
    deploy(db, player, battle, now, fields or {})
    charge_leader_turn(db, player, battle, now)
    db.execute(
        "INSERT INTO game.battles(id,channel,data) VALUES (%s,%s,%s)",
        (battle["id"], player["channel"], Jsonb(battle)),
    )
    save_world(db, player["channel"], world)
    return battle


def aggro(db, player, field, world, now, fields=None):
    data = player[DATA]
    slots = field.get(FIELD_SLOTS)
    if not slots or not eligible(data, field):
        return
    if point(data[POSITION]) in field.get(ROAD_BUFFER, ()):
        return
    bonus = int(world_gear.incense_active(data, player.get(world_gear.CHANNEL), now))
    monster = aggressive_monster(data, slots, world, radius_bonus=bonus)
    if monster is not None:
        engage(db, player, field, world, monster, now, fields)


def grant_result(db, player, field, monster, battle, outcome, result, now):
    pid, data = player["id"], player["data"]
    db.execute(
        "INSERT INTO game.rewards(battle,player,xp,coins) VALUES (%s,%s,0,%s)",
        (battle["id"], pid, result["coins"]),
    )
    defeated_species = set()
    for unit in battle["units"]:
        if unit["side"] == ENEMY_SIDE and not unit["hp"]:
            defeated_species.add(unit["appearance"])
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

    if pid in battle.get(WORLD_ACTORS, ()) and story_regions.is_world_player(data):
        season_equipment.complete(db, player, battle, now)
        if outcome == game_states.BATTLE_WIN:
            season_goals.record(db, player, Goal.VICTORIES, battle["id"], now)
    if outcome == game_states.BATTLE_WIN:
        story_first_hunt.ensure_practice_fiber(data, defeated_species, result["materials"])
    from app.domain import battle_learning
    from app.learning_policy import readable_policy

    if (battle_learning.REVIEWS in battle and outcome in (game_states.BATTLE_WIN, game_states.BATTLE_LOSS)
            and battle.get(BATTLE_STATUS) == game_states.BATTLE_ACTIVE
            and data.get(BATTLE_ID) == battle[ID] and pid in battle[world_drops.PARTICIPANTS]):
        if policy := readable_policy(data):
            battle_learning.settle(battle, pid, data, policy.lessons)
    settle_battle(data, pid, battle, now)
    data[COINS] = apply_currency_reward(data[COINS], result["coins"])
    if world_drops.FINISHES in battle and story_regions.is_world_player(data):
        world_drops.grant(data, battle, pid, result["materials"], now)
    else:
        for item in result["materials"]:
            raw_stock.credit(data, item["materialId"], item["quantity"], raw_stock.BATTLE, battle["id"])
    if (
        outcome == game_states.BATTLE_SURRENDER
        and read_health_hundredths(data) > HEALTH_POINT_FRACTION_SCALE
        and settlement_draw(battle, ESCAPE_HEALTH, secrets.randbelow, player_id=pid)(100) < 20
    ):
        write_health_hundredths(data, HEALTH_POINT_FRACTION_SCALE, data[HP])
    if outcome == game_states.BATTLE_LOSS or read_health_hundredths(data) <= 0:
        pos = safe_start_position(field)
        data.update(position=pos, lastPosition=pos, healthRecoveryPending=True, soloRecoveryAt=now)
    attach_final_action(result, battle, outcome)
    recent = result
    if outcome == game_states.BATTLE_WIN and story_regions.is_world_player(data):
        recent = world_drops.solo_report(result, battle, pid)
    data.update(
        mode=game_states.PLAYER_FIELD,
        battleId=None,
        lastResult=recent,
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
    distribute(db, player, battle, result)
    grant_result(db, player, field, monster, battle, outcome, result, now)
    world_mutations.count_battle(world, battle)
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


def perform(db, player, field, world, battle, action, now, *, leader=None):
    """행동자는 현재 참가자다. 실시간 파티에서는 잠근 진행자도 넘겨 다음 자기 턴 비용을 정산한다."""
    data = player["data"]
    previous_turn = battle[TURN_ID]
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
    while True:
        if automatic:
            before = battle["units"][battle.get("actorIndex", 0)].get("ap", 0)
            action = Action(
                battleId=battle["id"], turnId=battle["turnId"], endTurn=False, **player_auto_step(battle)
            )
        hero = battle["units"][battle.get("actorIndex", 0)]
        outcome = turn(battle, action, data)
        remember_world_actor(data, battle, player["id"], action.type, hero)
        if action.type == game_states.ACTION_ATTACK or (
            action.type == game_states.ACTION_SKILL
            and action.actionId not in sword.GUARDS
            and hero["battleSkillActions"][action.actionId]["skillId"] == LONGSWORD_TECHNIQUE
        ):
            if wear_weapon(db, player, battle, now):
                hero["attack"], hero["defense"] = player_stats(data)
                if (hero.get(EQUIPMENT, {}).get(SLOTS, {}).get(MAIN_HAND) or {}).get(CATEGORY) == LONGSWORD:
                    hero[BASIC_ATTACK_AVAILABLE] = False
            hero["equipment"] = data.get("equipmentLoadout") or {"slots": {}}
        if not automatic or outcome or not battle.get("continuingTurn"):
            break
        require(hero["ap"] < before, rule_codes.INVALID_AUTOMATION, "행동력 소모를 확인하세요.")
    # 패배 처리 중에도 턴 번호가 증가할 수 있다. 실제 다음 턴이 열린 경우만 정산한다.
    if not outcome and battle[TURN_ID] != previous_turn:
        charge_leader_turn(db, player if leader is None else leader, battle, now)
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
    """빈칸과 선공 간격을 모두 확보한 경우에만 새 인스턴스로 교체한다."""
    changed = False
    for m in world[MONSTERS]:
        if not m.get("soloRespawn") or m[STATE] != game_states.MONSTER_COOLDOWN or now < m["until"]:
            continue
        slot = field[FIELD_SLOTS].get(m[ID])
        if not slot:
            continue
        group = slot[GROUP]
        placement = group[PLACEMENT]
        others = [other for other in world[MONSTERS] if other is not m]
        occupied = {point(other[POSITION]) for other in others}
        size = slot[spawn_policy.ENCOUNTER][SIZE]
        allowed = monster_spawn_cells(field, size)
        if placement[PLACEMENT_TYPE] == game_states.PLACEMENT_FIXED:
            pos = placement[spawn_policy.POSITIONS][slot[spawn_policy.INDEX]].copy()
            if point(pos) in occupied or point(pos) not in allowed:
                continue
            if not spawn_policy.separated_cells([point(pos)], group, others):
                continue
        else:
            occupied.update(
                point(p)
                for s in field[FIELD_SLOTS].values()
                for p in s[GROUP][PLACEMENT].get(spawn_policy.POSITIONS, [])
            )
            occupied.update((point(m[POSITION]), point(m[spawn_policy.MOVEMENT][spawn_policy.ORIGIN])))
            free = allowed - occupied
            choices = spawn_candidates(free, placement, size, field[TERRAIN], field[SPAWN])
            choices = spawn_policy.separated_cells(choices, group, others)
            if not choices:
                continue
            x, y = random.choice(choices)
            pos = dict(column=x, row=y)
        count = roll_spawn_count(slot[spawn_policy.ENCOUNTER])
        m.pop("soloRespawn")
        m.update(
            monsterInstanceId=str(uuid4()),
            enemyCount=count,
            position=pos,
            state=game_states.MONSTER_AVAILABLE,
            until=0,
            facing=DEFAULT_FACING,
            disposition=group[DISPOSITION],
            movement=dict(group[spawn_policy.MOVEMENT], origin=pos.copy(), nextAt=0, turn=0),
        )
        spawn_policy.mark_spawn(m, group, slot[spawn_policy.ENCOUNTER])
        world_mutation_spawn.assign(world, field, m)
        changed = True
    return changed


def recover_defeated(db, channel, now, field=None):
    """이번 서버에서 패배한 플레이어만 회복한다. 명령이 잠근 행은 다음 주기에 처리한다."""
    rows = db.execute(
        """SELECT id,data,seen FROM game.players WHERE channel=%s AND NOT active
        AND data->>'mode'='FIELD' AND data ? 'soloRecoveryAt'
        AND data->'healthRecoveryPending'='true'::jsonb FOR UPDATE SKIP LOCKED""",
        (channel,),
    ).fetchall()
    changed = False
    for row in rows:
        data = row[DATA]
        # 같은 분을 두 번 지급하지 않는다. 휴식 만료 뒤에는 남은 시간만 자동 정산한다.
        rested = False
        if field is not None and SETTLED_AT in data:
            rested = settle_field_rest(row, {data[MAP_ID]: field}, now)
        if SETTLED_AT not in data and SOLO_RECOVERY_AT in data:
            window = recovery_window(data[SOLO_RECOVERY_AT], now)
            if window.minutes:
                rested = True
                if recover_offline_health(data, window.minutes):
                    del data[SOLO_RECOVERY_AT]
                else:
                    data[SOLO_RECOVERY_AT] = window.settled_at
        if not rested:
            continue
        advance_version(data)
        db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), row["id"]))
        changed = True
    return changed
