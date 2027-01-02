"""공개 원장으로 구성하는 1인 필드 전투. 실행 중인 전투는 시작 시점의 수치를 사용한다."""
from contextlib import contextmanager
from operator import itemgetter
from typing import NamedTuple

from app import story_duel
from app.domain import support_magic, battle_learning
from app.learning_policy import readable_policy
from app.domain.battle_skills import DAMAGE_EFFECTS, EFFECT
from app.story_fields import STORY_LAYOUTS
from app.domain.encounter_arenas import GUARDIAN_ARENA, REGION_ARENAS, encounter_candidates
from app.swordplay_ai import sword_choice
from app.domain import common_actions as common
from app.domain import swordplay as sword
from app.battle_commands import Action
from slime_engine.battle_actions import action_effects, spend_ap
from slime_engine.geometry import grid_distance, within_range
from slime_engine.targeting import (
    ATTACK_RANGE, PROTECTED_BY_ID, PROTECTING_ID, in_attack_range, preferred_target, skill_range,
)
from app.domain.action_points import (
    AP, AP_COST, RECOVERY_PENALTY, basic_attack_cost, battle_action_costs, can_accumulate_ap, guard_cost,
)
from app.domain.battle_footprint import APPEARANCE, ID, POSITION, UNITS
from app.domain.battle_skills import SKILL_ID
from app.domain.battle_stats import (
    BASIC_ATTACK_AVAILABLE, EQUIPMENT,
    ATTACK_PERCENT, ATTACK_VALUE, BODY, DEFENSE_VALUE, GUARDING, HP, HP_OFFSET, MAIN_HAND, SUPPORT_LEVEL,
    WEAR_LOSS, WEAR_POLICY, exact_hp, health_ratio, hit_damage, monster_attack, roll_weapon_wear,
)
from app.domain.rewards import COINS
from app.combat_stats import (
    DURABILITY, LONGSWORD_TECHNIQUE, PHYSICAL_ACTIVITY, SLOTS, player_stats as player_stats,
)
from app import hunt_drops, rule_codes
from app.domain import battle_stance, field_points, story_regions, world_drops, world_mutations, world_research
from app.domain.player import DATA
from app.domain import battle_priorities, game_states, habitat_skills, spore_snail

from app import escort_ai, story_companions as companions
from app.postgres_game_battle_view import add_client_fields
from app.postgres_game_movement import (
    MOVEMENT_RANDOM, SIDE, approach, attack_approach, follow_path, initialize_movement, move,
    preview, preview_paths, surface, validated_path,
)
import secrets
from string import hexdigits
from uuid import uuid4

from app.battle_settlement_random import LOOT, settlement_draw
from app.battle_damage import DAMAGE_RANDOM, initialize_damage_random, physical_damage, roll_attack_damage
from app.map_asset_source import (MapLockChangedDuringRead, open_verified_map_read_snapshot,
                                  read_verified_map_source_document)
from app.postgres_game_inventory import catalog
from app.postgres_game_monsters import equip_monster, decide
from app.postgres_game_tactics import (
    best_secondary, open_cells, parried, direct_melee_attack, take_return_wind, finish_return_wind, automatic_watch_cell, interrupt_step,
    ACTION_ID, ALWAYS, AUTOMATIC_PATTERN, CONDITION, GUILD_THRUST, HP_PERCENT as HP_PERCENT, SELF_HP, SKILL_ACTIONS, execute_skill, guild_spear,
    health_threshold, hit_target, meets_skill_requirements, recover_ap, release_broken_links, skill_choice,
)
from app.postgres_game_world import BATTLEFIELD_PATH, field_visuals
from app.domain.battle_lighting import MIST_LAKE, battle_fog, battle_lighting
from app.domain.map_obstacles import OBJECTS
from app.domain.spawn_count import spawned_enemy_count
from app import story_first_hunt
from slime_engine.field_spawn import in_safe_zone
from app.domain.vitality import SPAWN
from app.rule_errors import RuleError, require
from slime_engine.battlefield import EXPLICIT_LAYOUT, OBSTACLE_LAYOUT, validate_explicit_field, validate_obstacle_links
from slime_engine.spawn import select_battle_positions, spawn_positions
from slime_engine.units import SIZE, resolve_size
from app.domain.field_terrain import MOVEMENT_VERSION, RAMP_MOVEMENT
from slime_engine.terrain import RAMPS, ElevationGridError
from slime_engine.health import damage_loss
from app.terrain_costs import BATTLE_COSTS
from app.domain.health_precision import display_health_ceiling, read_health_hundredths, write_health_hundredths

HIT_OUTCOME = "hit"
MISS_OUTCOME = "miss"
SPECTATOR_ACTIONS = "spectatorActions"
COMBAT_SKILL_POLICY = "combatSkillPolicy"
UNARMED_ATTACK = "unarmedAttack"
LEARNED_SKILLS = "learnedSkills"
BASE_STATS = "baseStats"
DROPS = "drops"
DISSECTION_LEVEL = world_drops.LEVEL
LOOT_ROLLS = "lootRolls"
AUTO_COMMAND_TYPE = "type"
ACTOR_INDEX = "actorIndex"
SKILL_USES = "skillUses"
TURN_ID = "turnId"
PARTICIPANTS = "participants"
FP_PAYER_ID = "fpPayerId"
FP_CHARGED_TURN = "fpChargedTurnId"
TURN_FP_COST = 1
ROUND_STARTED = "roundStarted"
CONTINUING_TURN = battle_stance.CONTINUING
BATTLE_STATUS = "status"
MOVE_ACTION = escort_ai.MOVE
APPROACH_ACTION = "APPROACH"
FORMAT = "solo-field-1"
FIXED_SELECTION = "fixed"
WORLD_UNAVAILABLE = rule_codes.WORLD_UNAVAILABLE
DISPLAY_PROPERTIES = "sprite-display-properties.yaml"
BATTLE_FORMAT_KEY = "format"
BATTLE_ACTIVE = game_states.BATTLE_ACTIVE
BATTLE_REVIEW = rule_codes.INVALID_BATTLE
BATTLE_GUIDANCE = "진행 전투와 저장 기록이 일치하지 않습니다. 관리자에게 전투 복구 또는 정산을 요청하세요."
ENGAGED_STATE = "ENGAGED"
ENEMY_SIDE = game_states.ENEMY_SIDE
ALLY_SIDE = game_states.ALLY_SIDE
STORY_PREFIX = "story:"


FIELD_NAME = "name"
FIELD_VIEW = "view"
FIELD_LOCK = "lock"


def valid_random(state):
    return (isinstance(state, dict) and isinstance(state.get("seed"), str) and len(state["seed"]) == 64
            and all(character in hexdigits for character in state["seed"])
            and type(state.get("counter")) is int and state["counter"] >= 0)


def linked_encounter(battle, player, world, field):
    """스토리는 진행 요청, 필드는 점유 중인 개체와 실행 시점의 보상 규칙으로 대조한다."""
    if "storySceneId" in battle:
        from app.story_playback import current
        scene, _, state, _ = current(player["data"])
        return (battle["storySceneId"] == scene and battle["monsterId"] == STORY_PREFIX + scene
                and battle["storyRequest"] and battle["storyRequest"] == state.current_request_id
                and "drops" not in battle and "monsterInstanceId" not in battle)
    monsters = [m for m in world["monsters"] if m.get("battleId") == battle["id"]]
    if len(monsters) != 1:
        return False
    monster = monsters[0]
    if (monster["state"] != ENGAGED_STATE or monster["id"] != battle["monsterId"]
            or not monster["monsterInstanceId"] or monster["monsterInstanceId"] != battle["monsterInstanceId"]):
        return False
    drops = battle["drops"]
    if type(drops["coins"]) is not int or drops["coins"] < 0 or not isinstance(drops["materials"], list):
        return False
    if field is None:
        return battle["respawnSeconds"] >= 0
    slot = field["slots"][monster["id"]]
    species = slot["encounter"]["speciesId"]
    return (drops == field["drops"][species] and battle["respawnSeconds"] == slot["group"]["respawnSeconds"]
            and all(u["appearance"] == species for u in battle["units"] if u["side"] == ENEMY_SIDE))


def matches_progress(db, player, battle, worker):
    """worker는 이벤트 본문을 읽을 권한이 없으므로 시작 이후 연속된 발행 순번을 확인한다."""
    pid, epoch, head = player["id"], player["epoch"], player["head"]
    projected = public_battle(battle, pid, player["data"]["name"])
    if worker:
        first = head - battle["version"]
        record = db.execute("""SELECT count(*) AS total,min(created) AS started FROM game.events
            WHERE player=%s AND epoch=%s AND seq BETWEEN %s AND %s""", (pid, epoch, first, head)).fetchone()
        return record["total"] == battle["version"] + 1 and record["started"] == battle["startedAt"]
    record = db.execute("""SELECT payload->'battle' AS battle FROM game.events
        WHERE player=%s AND epoch=%s AND seq=%s""", (pid, epoch, head)).fetchone()
    if not record or not isinstance(record["battle"], dict):
        return False
    saved = record["battle"]
    return all(saved[key] == projected[key] for key in (
        "id", "status", "version", "turnId", "monsterId", "participants", "units", "battlefield"))


def compatible_battle(db, player, world, battle, field=None, *, worker=False):
    """형식만 누락된 1인 전투의 사본을 반환한다. 성공한 명령의 기존 트랜잭션에서만 저장한다."""
    if not isinstance(battle, dict):
        return None
    if BATTLE_FORMAT_KEY in battle:
        return battle if battle[BATTLE_FORMAT_KEY] == FORMAT else None
    if worker and field is None:
        return None
    try:
        if (battle["status"] != BATTLE_ACTIVE or "partyId" in battle or "result" in battle
                or battle["id"] != player["data"]["battleId"] or battle["channel"] != player["channel"]
                or battle["participants"] != [player["id"]] or battle["units"][0]["id"] != player["id"]
                or type(battle["version"]) is not int or not 0 <= battle["version"] < player["head"]
                or type(battle[TURN_ID]) is not int or battle[TURN_ID] < 1
                or not battle["mapId"] or (field is not None and field[FIELD_NAME] != battle["mapId"])
                or not valid_random(battle[DAMAGE_RANDOM]) or battle["equipmentWearPolicy"] != catalog()["wear"]):
            return None
        if not isinstance(battle["startedAt"], (int, float)) or battle.get(ACTOR_INDEX, 0) != 0:
            return None
        units = battle["units"]
        if units[0]["side"] != ALLY_SIDE or not isinstance(battle["battlefield"], dict):
            return None
        if "autoPlay" in battle:
            auto = battle["autoPlay"]
            if (not isinstance(auto["connection"], str) or not auto["connection"]
                    or type(auto["generation"]) is not int or type(auto["nextAt"]) not in (int, float)
                    or units[0].get("automaticPlay") is not True):
                return None
        if len({unit["id"] for unit in units}) != len(units) or not any(u["side"] == ENEMY_SIDE for u in units):
            return None
        if any(type(unit[k]) is not int for unit in units for k in ("attack", "defense", "hp")):
            return None
        if "apCosts" in battle["battlefield"] or MOVEMENT_RANDOM in battle:
            if not valid_random(battle[MOVEMENT_RANDOM]):
                return None
        if not linked_encounter(battle, player, world, field) or not matches_progress(db, player, battle, worker):
            return None
    except (KeyError, IndexError, ValueError, TypeError, AttributeError, StopIteration):
        return None
    return dict(battle, format=FORMAT)


def _validate_arena_source(raw: dict) -> None:
    """신규 명시적 전장만 추첨 전에 검사한다. 이전 전장은 기존 후보 목록을 유지한다."""
    if raw.get(OBSTACLE_LAYOUT) != EXPLICIT_LAYOUT:
        return
    try:
        _, _, blocked = validate_explicit_field(raw)
        validate_obstacle_links(raw, blocked)
    except ValueError as error:
        raise RuleError(WORLD_UNAVAILABLE, str(error)) from error


class ArenaLockChanged(RuleError):
    """전장 조회 중 필드와 맵의 잠금 버전이 달라진 경우다."""


@contextmanager
def _arena_snapshot(expected_lock):
    """전장 조회 전후의 잠금 변경만 동일한 규칙 오류로 전달한다."""
    message = "맵 잠금이 변경되었습니다."
    try:
        with open_verified_map_read_snapshot() as snapshot:
            if expected_lock != snapshot[1]:
                raise ArenaLockChanged(WORLD_UNAVAILABLE, message)
            yield
    except MapLockChangedDuringRead as error:
        raise ArenaLockChanged(WORLD_UNAVAILABLE, message) from error


def arena(field, identifier, *, fixed=False):
    """일반 조우와 지정 전장 모두 지형과 배치물 표시 속성을 같은 잠금에서 읽는다."""
    with _arena_snapshot(field[FIELD_LOCK]):
        layouts = field.get(STORY_LAYOUTS, {})
        if fixed and identifier in layouts:
            raw = layouts[identifier]
            if raw.get(OBSTACLE_LAYOUT) != EXPLICIT_LAYOUT:
                raise RuleError(WORLD_UNAVAILABLE, "전용 지형의 장애물 배치가 누락되었습니다.")
        else:
            raw = read_verified_map_source_document(BATTLEFIELD_PATH.format(identifier))["data"]
        _validate_arena_source(raw)
        properties = read_verified_map_source_document(DISPLAY_PROPERTIES)["data"] if raw.get(OBJECTS) else {}
        visuals = field_visuals({}, raw, properties)
        if FIELD_NAME in field:
            outdoor = field.get(FIELD_VIEW, {})
            visuals.update(battle_lighting(field[FIELD_NAME], outdoor, visuals[OBJECTS]))
            if field[FIELD_NAME] == MIST_LAKE:
                cells = (pos for pos, pair in field.get(REGION_ARENAS, {}).items() if identifier in pair)
                visuals.update(battle_fog(outdoor, raw, cells))
            visuals.update(name=raw.get(FIELD_NAME, identifier), sourceMapId=field[FIELD_NAME])
        if fixed:
            visuals.update(selection=FIXED_SELECTION)
    try:
        terrain = surface(raw, table=field[BATTLE_COSTS]) if BATTLE_COSTS in field else surface(raw)
    except ElevationGridError as error:
        raise RuleError(WORLD_UNAVAILABLE, str(error)) from error
    return dict(
        **visuals,
        id=identifier,
        columns=raw["columns"],
        rows=raw["rows"],
        **terrain,
        terrainMovementVersion=raw.get(MOVEMENT_VERSION, RAMP_MOVEMENT),
        ramps=raw.get(RAMPS, []),
        **spawn_positions(raw),
    )


def eligible(data, field):
    return (
        data.get("mode") == game_states.PLAYER_FIELD
        and not data.get("battleId")
        and not data.get("partyId")
        and not data.get("healthRecoveryPending")
        and not data.get("requiresStartSpawn")
        and not data.get("fieldRestStartedAt")
        and data.get("attributes", {}).get("body")
        and "hp" in data
        and read_health_hundredths(data) > 0
        and not in_safe_zone(data[POSITION], field[SPAWN])
    )


def start(player, field, monster, now, *, party=False):
    """파티 조우는 대장의 파티 ID가 임시 해제되므로 호출자가 명시해 개인 실습을 제외한다."""
    data = player["data"]
    require(eligible(data, field), rule_codes.INVALID_PARTICIPANT, "안전구간 밖의 1인 필드 캐릭터가 필요합니다.")
    slot = field["slots"][monster["id"]]
    encounter = slot["encounter"]
    species = encounter["speciesId"]
    stats = field["species"][species]
    candidates = encounter_candidates(field, monster)
    require(bool(candidates), WORLD_UNAVAILABLE, "조우 위치에 전투 영역이 없습니다.")
    identifier = secrets.choice(candidates)
    board = arena(field, identifier, fixed=True) if identifier == GUARDIAN_ARENA else arena(field, identifier)
    enemy_hp = stats[HP]
    if party:
        count = spawned_enemy_count(monster, encounter)
    else:
        count = story_first_hunt.encounter_count(data, field[FIELD_NAME], monster, encounter)
        if species == story_first_hunt.CRAWLER and story_first_hunt.practice_target(data, field[FIELD_NAME], species):
            enemy_hp = min(enemy_hp, story_first_hunt.PRACTICE_CRAWLER_HP)
    positions = select_battle_positions(board, 1, count)
    attack, defense = player_stats(data)
    units = [
        dict(
            id=player["id"],
            side=ALLY_SIDE,
            position=positions["ally"][0],
            hp=display_health_ceiling(data),
            attack=attack,
            defense=defense,
            range=[1, 1],
        )
    ]
    power = monster_attack(stats[BODY], stats[SUPPORT_LEVEL], stats[ATTACK_PERCENT])
    for index, pos in enumerate(positions["enemy"]):
        units.append(
            dict(
                id=f"enemy-{index}",
                side=ENEMY_SIDE,
                position=pos,
                appearance=species,
                sizeClass=resolve_size(encounter.get(SIZE), species),
                hp=enemy_hp,
                maxHp=enemy_hp,
                attack=power,
                defense=stats["defense"],
                range=stats[ATTACK_RANGE],
            )
        )
        equip_monster(units[-1], species, encounter.get("skillVariantId"))
        if story_regions.is_world_player(data) and monster.get(world_mutations.TRAIT):
            units[-1][world_mutations.TRAIT] = monster[world_mutations.TRAIT]
    battle_catalog = catalog()
    battle = dict(
        id=str(uuid4()),
        format=FORMAT,
        **battle_action_costs(battle_catalog),
        status=BATTLE_ACTIVE,
        version=0,
        turnId=1,
        participants=[player["id"]],
        channel=player["channel"],
        mapId=field[FIELD_NAME],
        monsterId=monster["id"],
        monsterInstanceId=monster["monsterInstanceId"],
        units=units,
        battlefield=board,
        drops=field["drops"][species],
        dissectionLevel=data.get("skills", {}).get("monster_dissection", 0),
        respawnSeconds=slot["group"]["respawnSeconds"],
        startedAt=now,
    )
    if story_regions.is_world_player(data):
        world_drops.freeze(battle, hunt_drops.release()[4], [(player[ID], player[ID], data)])
    if not party and (policy := readable_policy(data)) and not story_first_hunt.practice_target(data, field[FIELD_NAME], species):
        battle_learning.begin(battle, player[ID], data, policy.lessons)
    battle["equipmentWearPolicy"] = battle_catalog["wear"].copy()
    initialize_movement(battle, catalog=battle_catalog)
    initialize_damage_random(battle)
    monster.update(state=ENGAGED_STATE, battleId=battle["id"])
    data.pop("spectatorResult", None)
    data.pop("spectatedBattleId", None)
    data.update(mode=game_states.PLAYER_IN_BATTLE, battleId=battle["id"])
    return battle


def charge_turn(battle: dict, leader: dict, now: float) -> None:
    """새로 열린 진행자 턴의 비용만 정산한다. 호출자가 진행자 데이터에 계정 FP를 연결한다."""
    if battle[BATTLE_STATUS] != BATTLE_ACTIVE or battle.get(ACTOR_INDEX, 0) != 0:
        return
    payer = battle[PARTICIPANTS][0]
    current = battle[TURN_ID]
    charged = battle.get(FP_CHARGED_TURN, 0)
    require(
        payer == leader[ID] == battle[UNITS][0][ID] == battle.get(FP_PAYER_ID, payer)
        and type(current) is int and type(charged) is int and 0 <= charged <= current and current > 0,
        BATTLE_REVIEW, BATTLE_GUIDANCE,
    )
    if charged == current:
        return
    data = leader[DATA]
    field_points.recover(data, now)
    data[field_points.BALANCE] -= TURN_FP_COST
    battle[FP_PAYER_ID] = payer
    battle[FP_CHARGED_TURN] = current


def starts_round(battle: dict) -> bool:
    """첫 참가자의 첫 행동에서만 전 라운드의 방어·보호가 끝난다."""
    return not (battle.get(ACTOR_INDEX, 0) or battle.get(ROUND_STARTED) or battle.get(CONTINUING_TURN))


def projected_turn(battle: dict) -> dict:
    """조회에서는 동료 복원과 방어 만료를 사본에만 적용한다. 종료된 전투의 마지막 상태는 유지한다."""
    projected = companions.projected_battle(battle)
    if projected.get(BATTLE_STATUS, BATTLE_ACTIVE) != BATTLE_ACTIVE or not starts_round(projected):
        return projected
    if projected is battle:
        projected = {**battle, UNITS: [unit.copy() for unit in battle[UNITS]]}
    clear_previous_guard(projected)
    return projected


def public_battle(battle, viewer=None, player_name=None):
    battle = projected_turn(battle)
    view = {key: battle[key] for key in ("id", "status", "version", "turnId", "monsterId", "battlefield")}
    view["units"] = [
        {
            key: u[key]
            for key in (
                "id",
                "side",
                "position",
                "hp",
                "appearance",
                "sizeClass",
                "monsterVariantId",
                battle_stance.STANCE, world_mutations.TRAIT, world_mutations.SPENT,
                spore_snail.PHASE,
                spore_snail.POISON,
                habitat_skills.HIDDEN,
                habitat_skills.MUDDY,
                *support_magic.EFFECTS,
                RECOVERY_PENALTY,
                "range",
                "name",
                "sourceKind",
                AP,
                "maxAp",
                "automaticPlay",
            )
            if key in u
        }
        for u in battle["units"]
    ]
    actor = battle["units"][battle.get(ACTOR_INDEX, 0)]
    if "partyId" in battle:
        view.update(ready=battle["ready"], votes=battle["votes"], preparationDeadline=battle["preparationDeadline"],
                    currentActorId=actor["id"] if battle["status"]==game_states.BATTLE_ACTIVE else None)
    arrivals = None
    if MOVEMENT_RANDOM in battle and battle["status"] == game_states.BATTLE_ACTIVE and viewer in (None, actor["id"]):
        # 이 응답 안에서만 비용과 전술 화면이 같은 경로를 공유한다. 저장 전투에는 남기지 않는다.
        arrivals = tuple(preview_paths(battle, actor))
        view["movementOptions"] = preview(battle, actor, arrivals=arrivals)
    if "lastMovement" in battle:
        view["lastMovement"] = battle["lastMovement"]
    own = next((u for u in battle["units"] if u["id"]==viewer), actor)
    view["battleSkillActions"] = own.get("battleSkillActions", {})
    if "excludedSupporters" in battle:
        view["excludedSupporters"] = battle["excludedSupporters"]
    add_client_fields(view, battle, viewer, player_name, arrivals=arrivals)
    return view


def in_range(unit, pos, target):
    return in_attack_range(unit, pos, target)


def strike(battle, source, target, guard=False, defense_multiplier=1, *, preserve=False, intended=None):
    if sword.armed(source) and parried(battle, source, target):
        return 0
    if guard and target.get(GUARDING):
        guard = sword.guard_value(target)
    melee = direct_melee_attack(source) and (intended is None or intended is target)
    counter = take_return_wind(battle, source, target, melee)
    if counter:
        guard = sword.RETURN_REDUCTION
    maximum = hit_damage(source[ATTACK_VALUE], target[DEFENSE_VALUE], guard, defense_multiplier=defense_multiplier)
    maximum = battle_stance.basic_damage(source, target, maximum, preserve=preserve)
    if melee:
        maximum = common.melee_limit(target, maximum, guard, counter=counter)
    reduced = False
    if battle_learning.REVIEWS in battle and guard and not counter and sword.guard_value(target):
        unguarded = hit_damage(source[ATTACK_VALUE], target[DEFENSE_VALUE], False, defense_multiplier=defense_multiplier)
        unguarded = battle_stance.basic_damage(source, target, unguarded, preserve=preserve)
        if melee:
            unguarded = common.melee_limit(target, unguarded, False)
        reduced = maximum < unguarded
    damage = physical_damage(battle, source, target, maximum, roll_attack_damage, melee=melee)
    damage = world_mutations.direct_damage(target, damage)
    damage = support_magic.reduced_damage(source, target, damage, consume=True)
    previous_hp = target[HP]
    target[HP] = max(0, previous_hp - damage)
    if battle_learning.REVIEWS in battle and target[HP] < previous_hp:
        battle_learning.record_hit(battle, source, target, basic=not preserve, melee=melee, reduced=reduced)
    story_duel.release_ward(battle, target)
    release_broken_links(battle)
    if counter and damage:
        finish_return_wind(battle, target, source)
    return damage


def record_action(battle, actor, action, target=None, *, motion="melee", damage=None, healing=None,
                  action_id=None, movement=None, ap_before=None, intended=None, followup=False):
    """행동 종료 효과를 한 번 적용하고 회복 전 잔액을 기록한다. 중단된 이동도 실제로 지나간 칸의 비용만 남긴다."""
    unit = battle[UNITS][actor]

    def finish():
        enemies = [enemy for enemy in battle[UNITS] if enemy.get(SIDE) == ENEMY_SIDE]
        if spore_snail.finish_action(unit, enemies):
            release_broken_links(battle)

    def notify_hit():
        if target is not None:
            spore_snail.warn_on_hit(battle[UNITS][target], unit, damage)

    if unit.get(SIDE) == ALLY_SIDE:
        action_effects(followup=followup, damage=damage or 0, finish=finish, on_hit=notify_hit)
    if not followup:
        battle_learning.finish_action(battle, unit, action, action_id, movement)
    sequence = battle.get("actionCount", 0)
    if world_drops.FINISHES in battle and unit[SIDE] == ENEMY_SIDE and action in world_research.ACTION_TYPES:
        seen = unit.setdefault(world_research.SEEN, [])
        if action not in seen:
            seen.append(action)
    entry = dict(actorIndex=actor, action=action, turnId=battle[TURN_ID])
    if healing is not None:
        entry["healing"] = healing
    if ap_before is not None:
        remaining = battle[UNITS][actor][AP]
        entry.update(apCost=ap_before - remaining, apAfter=remaining)
    if movement:
        entry.update(movement)
    if damage is not None and intended is not None and target is not None and intended is not battle[UNITS][target]:
        entry.update(intendedTargetId=intended[ID])
    if damage is not None:
        entry["damage"] = damage
        if target is not None:
            victim = battle["units"][target]
            # 이후 턴의 HP로 과거 타격을 사망 처리하지 않는다.
            entry["targetHealthDepleted"] = victim["hp"] <= 0
            if victim["side"] == ENEMY_SIDE and unit[SIDE] == ALLY_SIDE:
                world_drops.record_finish(battle, unit, victim, sequence, action, damage, action_id)
            if victim["side"] == ALLY_SIDE:
                entry["targetHp"] = victim["hp"]
    if action_id is not None:
        entry[ACTION_ID] = action_id
        if unit.get(SKILL_ACTIONS, {}).get(action_id, {}).get(EFFECT) in support_magic.EFFECTS:
            motion = support_magic.SUPPORT_MOTION
    if target is not None:
        entry["presentation"] = dict(
            sequence=sequence,
            actorIndex=actor,
            targetIndex=target,
            motion=motion,
            hitTimes=[],
            outcomes=[MISS_OUTCOME if damage == 0 else HIT_OUTCOME],
        )
    battle["actionCount"] = sequence + 1
    battle[SPECTATOR_ACTIONS] = battle.get(SPECTATOR_ACTIONS, [])[-49:] + [entry]
    for source, victim, key, hit in battle.pop(sword.EXTRA_HITS, []):
        record_action(battle, source, game_states.ACTION_SKILL, victim, action_id=key, followup=True, **hit)


def wear_support_weapon(battle: dict, unit: dict) -> None:
    """동료·적의 전투 사본만 갱신한다. 무기가 부서지면 즉시 맨손 능력치를 적용한다."""
    weapon = unit[EQUIPMENT][SLOTS].get(MAIN_HAND)
    policy = battle.get(WEAR_POLICY)
    if not weapon or not weapon.get(DURABILITY) or not policy:
        return
    if not roll_weapon_wear(policy, secrets.randbelow):
        return
    weapon[DURABILITY] = max(0, weapon[DURABILITY] - policy[WEAR_LOSS])
    if weapon[DURABILITY]:
        return
    if unit[SIDE] == ENEMY_SIDE:
        unit[ATTACK_VALUE] = unit[UNARMED_ATTACK]
        unit[BASIC_ATTACK_AVAILABLE] = unit[LEARNED_SKILLS].get(PHYSICAL_ACTIVITY, 0) > 0
        return
    unit[ATTACK_VALUE], unit[DEFENSE_VALUE] = player_stats(
        dict(unit[BASE_STATS], equipmentLoadout=unit[EQUIPMENT])
    )


def world_damage_actions(actor):
    """등록된 공격만 고려한다. 방어·반격 대기는 직접 공격으로 세지 않는다."""
    for key, skill in actor.get(SKILL_ACTIONS, {}).items():
        if skill[EFFECT] in DAMAGE_EFFECTS and meets_skill_requirements(actor, key, skill):
            yield key, skill


def world_auto_stalled(battle, command):
    """기본 자동전투에서 AP를 이월해도 공격 수단이 없으면 다음 유료 턴 전에 멈춘다."""
    if world_drops.FINISHES not in battle or command[AUTO_COMMAND_TYPE] != game_states.ACTION_END_TURN:
        return False
    actor = battle[UNITS][battle.get(ACTOR_INDEX, 0)]
    if actor.get(AUTOMATIC_PATTERN):
        return False
    if actor.get(BASIC_ATTACK_AVAILABLE, True) and can_accumulate_ap(actor, battle, basic_attack_cost(battle)):
        return False
    # 현재 쓸 수 있는 공격은 이미 선택을 마쳤다. AP가 더 필요할 때만 다음 턴을 기다린다.
    return not any(actor[AP] < skill[AP_COST] and can_accumulate_ap(actor, battle, skill[AP_COST])
                   for _, skill in world_damage_actions(actor))


def automatic_action(battle, actor, target):
    pattern = actor.get(AUTOMATIC_PATTERN)
    attack_cost = basic_attack_cost(battle)
    ap = actor.get(AP, attack_cost)
    role = actor.get("storyCombatRole")
    if role == companions.GUARD_ONLY:
        return companions.GUARD_ONLY
    if not pattern:
        choice = escort_ai.choose(battle, actor)
        if choice:
            return choice
    if guild_spear(actor):
        choice = skill_choice(battle, actor, dict(actionId=GUILD_THRUST))
        if choice:
            return choice
        thrust = actor[SKILL_ACTIONS][GUILD_THRUST]
        if ap <= 0 or not meets_skill_requirements(actor, GUILD_THRUST, thrust):
            return escort_ai.END_TURN
        steps = grid_distance(actor[POSITION], target[POSITION])
        if within_range(steps, *skill_range(thrust)) or not can_accumulate_ap(actor, battle, thrust[AP_COST]):
            return escort_ai.END_TURN
        return APPROACH_ACTION
    reachable = in_range(actor, actor[POSITION], target)
    basic_enabled = actor.get(BASIC_ATTACK_AVAILABLE, True)
    if not pattern:
        if actor.get(sword.POLICY) and (sword.armed(actor) or not basic_enabled or ap < attack_cost):
            choice = sword_choice(battle, actor)
            # 월드 기본 전술에서 방어만 반복하지 않도록 실제로 실행할 수 있는 공격을 먼저 찾는다.
            if (world_drops.FINISHES in battle and actor[ID] in battle.get(PARTICIPANTS, ())
                    and (not choice or choice[0] in sword.GUARDS)):
                if basic_enabled and reachable and ap >= attack_cost:
                    return game_states.ACTION_ATTACK
                for key, _ in world_damage_actions(actor):
                    attack = skill_choice(battle, actor, dict(actionId=key, condition=ALWAYS))
                    if attack:
                        return attack
                if not basic_enabled or not can_accumulate_ap(actor, battle, attack_cost):
                    return escort_ai.END_TURN
                choice = None
            if choice:
                return choice
            if sword.armed(actor) and sword.CUT in actor[SKILL_ACTIONS] and not reachable and ap > 0:
                return APPROACH_ACTION
        if not basic_enabled or not can_accumulate_ap(actor, battle, attack_cost):
            return escort_ai.END_TURN
        if reachable:
            return game_states.ACTION_ATTACK if ap >= attack_cost else escort_ai.END_TURN
        return APPROACH_ACTION if ap > 0 else escort_ai.END_TURN
    require(
        isinstance(pattern, dict)
        and pattern.get("version") == 1
        and isinstance(pattern.get("rules"), list)
        and 1 <= len(pattern["rules"]) <= 10,
        rule_codes.INVALID_PATTERN,
        "자동전투 패턴을 확인하세요.",
    )
    for rule in pattern["rules"]:
        condition = rule[CONDITION]
        if condition != ALWAYS:
            group = (
                [actor]
                if condition == SELF_HP
                else [u for u in battle["units"] if u["side"] == actor["side"]]
            )
            if not any(
                u[HP] and health_ratio(u) <= health_threshold(rule)
                for u in group
            ):
                continue
        action = rule["action"]
        if action == game_states.ACTION_SKILL:
            choice = skill_choice(battle, actor, rule)
            if choice:
                return choice
        if action == game_states.ACTION_ATTACK and (not basic_enabled or ap < attack_cost):
            continue
        if action == APPROACH_ACTION and ap <= 0:
            continue
        if (
            action == game_states.ACTION_END_TURN
            or (action == game_states.ACTION_ATTACK and reachable)
            or (action == APPROACH_ACTION and not reachable)
        ):
            return action
    return "END_TURN"


def automatic_approach(battle, actor, targets):
    """직접 설정한 접근 지시는 이동만 수행하고 기본 자동 전투는 공격할 여력까지 확인한다."""
    if guild_spear(actor):
        thrust = actor[SKILL_ACTIONS][GUILD_THRUST]
        return attack_approach(battle, actor, targets, [(skill_range(thrust), thrust[AP_COST])])
    if actor.get(AUTOMATIC_PATTERN):
        return approach(battle, actor, targets, [actor[ATTACK_RANGE]])
    return attack_approach(battle, actor, targets, [(actor[ATTACK_RANGE], basic_attack_cost(battle))])


def player_auto_step(battle):
    """현재 전투를 변경하지 않고 사거리 안의 적을 우선해 다음 명령을 고른다."""
    battle = projected_turn(battle)
    hero = battle["units"][battle.get(ACTOR_INDEX, 0)]
    require(AP in hero, rule_codes.INVALID_AUTOMATION, "AP 전투에서만 사용할 수 있습니다.")
    enemies = [u for u in battle["units"] if u["side"] == ENEMY_SIDE and u["hp"]]
    target = preferred_target(hero, enemies, order=battle_priorities.basic_target, priority=itemgetter(ID))
    choice = automatic_action(battle, hero, target)
    if isinstance(choice, escort_ai.EscortStep):
        return dict(type=MOVE_ACTION, position=choice.position)
    if choice in (companions.GUARD_ONLY, escort_ai.GUARD):
        if hero.get(sword.POLICY):
            key = sword.preferred_guard(hero)
            if key and hero[AP] >= hero[SKILL_ACTIONS][key][AP_COST]:
                return dict(type=game_states.ACTION_SKILL, actionId=key, targetId=hero[ID])
            return dict(type=escort_ai.END_TURN)
        return dict(type=escort_ai.GUARD if hero[AP] >= guard_cost(battle) else escort_ai.END_TURN)
    if isinstance(choice, tuple):
        key, _, recipient = choice
        command = dict(type=game_states.ACTION_SKILL, actionId=key, targetId=recipient[ID])
        if key == sword.POINT:
            command[POSITION] = automatic_watch_cell(battle, hero)
        if key == sword.DOUBLE:
            command[POSITION] = best_secondary(battle, hero, recipient)[0][POSITION]
        return command
    if choice == game_states.ACTION_ATTACK:
        return dict(type=game_states.ACTION_ATTACK, targetId=target["id"])
    if choice == APPROACH_ACTION:
        plan = automatic_approach(battle, hero, enemies)
        if plan and plan[2]:
            return dict(type=MOVE_ACTION, position=plan[2])
    return dict(type="END_TURN")


def record_automatic_move(battle, actor, index, destination):
    ap_before = actor.get(AP)
    movement = move(battle, actor, destination, after_step=interrupt_step)
    release_broken_links(battle)
    record_action(battle, index, MOVE_ACTION, movement=movement, ap_before=ap_before)


def can_continue_enemy_turn(battle: dict, enemy: dict, before: int) -> bool:
    """자기 대상 행동과 검술 마무리는 잔여 AP를 보존하면서 이번 턴의 추가 선택만 막는다."""
    if enemy.get(GUARDING) or enemy.get(COMBAT_SKILL_POLICY) != 1 or not 0 < enemy[AP] < before:
        return False
    return battle[SPECTATOR_ACTIONS][-1].get(ACTION_ID) not in (*common.SELF_ACTIONS, *sword.FINISHERS)


def automatic_turn(battle, actor, targets, guard=False):
    skill = habitat_skills.begin_action(actor, targets)
    if skill:
        action_id, recipient = skill
        units = battle[UNITS]
        record_action(battle, units.index(actor), game_states.ACTION_SKILL, units.index(recipient), action_id=action_id)
        return 0
    if spore_snail.consume_turn(actor, targets):
        record_action(battle, battle[UNITS].index(actor), escort_ai.END_TURN)
        return 0
    if actor.get(story_duel.WARD) and not actor.get(story_duel.SWARM):
        return 0
    if not actor.get(story_duel.TELEGRAPH):
        return resolve_automatic_turn(battle, actor, targets, guard)

    # 예고 후 대상이 빠져나가면 다른 칸으로 공격을 돌리지 않는다.
    threatened = story_duel.threatened_targets(actor, targets)
    if threatened:
        damage = resolve_automatic_turn(battle, actor, threatened, guard)
    elif (actor.get(story_duel.SWARM) or actor.get(story_duel.DANGER)
          or any(u[HP] and in_range(actor, actor[POSITION], u) for u in targets)):
        record_action(battle, battle[UNITS].index(actor), escort_ai.END_TURN)
        damage = 0
    else:
        damage = resolve_automatic_turn(battle, actor, targets, guard)
    story_duel.prepare_swing(actor, targets)
    return damage


def should_guard_after_attack(actor: dict, targets: list[dict]) -> bool:
    """인접한 검사 또는 체력이 절반 이하인 적이 공격을 마친 뒤 남은 AP로 방어한다."""
    if actor.get(COMBAT_SKILL_POLICY) != 1 or not actor.get(sword.POLICY) or actor.get(sword.STOPPED):
        return False
    if not sword.preferred_guard(actor) or actor.get(AP, 0) <= 0:
        return False
    if not sword.armed(actor) and health_ratio(actor) > escort_ai.HALF_HEALTH:
        return False
    return any(grid_distance(actor[POSITION], target[POSITION]) == 1 for target in targets)


def resolve_automatic_turn(battle, actor, targets, guard=False):
    living = [target for target in targets if target["hp"]]
    if not living:
        return 0
    index = battle[UNITS].index(actor)
    ap_before = actor.get(AP)
    if actor.get(COMBAT_SKILL_POLICY) == 1:
        choice, target = decide(battle, actor, living)
        if choice == MOVE_ACTION:
            record_automatic_move(battle, actor, index, target)
            return 0
    else:
        target = preferred_target(actor, living, order=battle_priorities.basic_target)
        choice = automatic_action(battle, actor, target)
    if isinstance(choice, escort_ai.EscortStep):
        record_automatic_move(battle, actor, index, choice.position)
        return 0
    if choice == game_states.ACTION_END_TURN and should_guard_after_attack(actor, living):
        choice = escort_ai.GUARD
    if choice in (companions.GUARD_ONLY, escort_ai.GUARD):
        if actor.get(sword.POLICY):
            key = sword.preferred_guard(actor)
            if not key or actor[AP] < actor[SKILL_ACTIONS][key][AP_COST]:
                record_action(battle, index, escort_ai.END_TURN)
                return 0
            execute_skill(battle, actor, actor[SKILL_ACTIONS][key], actor, key)
            record_action(battle, index, game_states.ACTION_SKILL, action_id=key, ap_before=ap_before)
            return 0
        cost = guard_cost(battle)
        if AP in actor and actor[AP] < cost:
            record_action(battle, index, escort_ai.END_TURN)
            return 0
        if AP in actor:
            actor[AP] = spend_ap(actor[AP], cost)
        actor[GUARDING] = True
        record_action(battle, index, escort_ai.GUARD, ap_before=ap_before)
        return 0
    if isinstance(choice, tuple):
        key, skill, recipient = choice
        hit = dict(intended=recipient)
        recipient = execute_skill(battle, actor, skill, recipient, key, hit=hit) or recipient
        if actor.get(COMBAT_SKILL_POLICY) and skill.get(EFFECT) in support_magic.EFFECTS:
            actor.setdefault(support_magic.USED, []).append(key)
        victim = None if key in (*sword.FINISHERS, *common.SELF_ACTIONS) else battle[UNITS].index(recipient)
        record_action(battle, index, game_states.ACTION_SKILL, victim, ap_before=ap_before,
                      motion="thrust" if key == GUILD_THRUST else "melee", action_id=key, **hit)
        if skill[SKILL_ID] == LONGSWORD_TECHNIQUE and key not in sword.GUARDS:
            wear_support_weapon(battle, actor)
        return 0
    if choice == game_states.ACTION_END_TURN:
        record_action(battle, index, "END_TURN")
        return 0
    if choice == APPROACH_ACTION:
        plan = automatic_approach(battle, actor, living)
        if plan and plan[2]:
            record_automatic_move(battle, actor, index, plan[2])
        else:
            record_action(battle, index, "END_TURN")
        return 0
    if AP in actor:
        actor[AP] = spend_ap(actor[AP], basic_attack_cost(battle))
    intended = target
    target, multiplier = hit_target(battle, intended)
    victim = battle["units"].index(target)
    before_hp = target[HP]
    before_units = exact_hp(target)
    damage = strike(battle, actor, target, target.get(GUARDING, False) or (guard and victim == 0), multiplier, intended=intended)
    world_mutations.absorb(actor, battle[TURN_ID], before_units - exact_hp(target))
    story_duel.absorb(actor, before_hp - target[HP])
    record_action(battle, index, game_states.ACTION_ATTACK, victim, damage=damage, ap_before=ap_before, intended=intended,
                  motion=actor.get(story_duel.MOTION, story_duel.MELEE))
    if actor["side"] == ALLY_SIDE:
        wear_support_weapon(battle, actor)
    return damage if victim == 0 else 0


def clear_previous_guard(battle: dict) -> None:
    if not starts_round(battle):
        return
    for unit in battle[UNITS]:
        if unit[SIDE] == ALLY_SIDE:
            for key in (PROTECTING_ID, PROTECTED_BY_ID, GUARDING):
                unit.pop(key, None)


class ActionPlan(NamedTuple):
    """동료 복원은 기존 순서를 유지하고 새 유닛만 뒤에 붙이므로 사본의 대상 인덱스를 재사용한다."""
    fixed_cost: int = 0
    target_index: int | None = None
    path: list[dict] | None = None
    secondary_index: int | None = None
    cell: dict | None = None
    preserve: bool = False


def prepare_action(battle: dict, action: Action) -> ActionPlan:
    """명령을 거절해도 저장된 동료 배치와 보호 관계가 남도록 실행 전 사본에서 검증한다."""
    require(action.turnId == battle[TURN_ID], rule_codes.STALE_TURN, "현재 턴을 확인하세요.")
    projected = projected_turn(battle)
    units = projected[UNITS]
    hero = units[projected.get(ACTOR_INDEX, 0)]
    if action.type == battle_stance.ACTION:
        require(action.targetId is None and action.position is None and action.enabled is None
                and battle_stance.can_switch(projected, hero, action.actionId),
                rule_codes.INVALID_ACTION, "태세 변경은 첫 행동에 1 AP로 다른 태세를 선택하세요.")
        return ActionPlan(fixed_cost=battle_stance.COST)
    if action.type == game_states.ACTION_ATTACK:
        require(hero.get(BASIC_ATTACK_AVAILABLE, True), rule_codes.INVALID_ATTACK, "기본 공격을 사용할 수 없습니다.")
        attack_id = getattr(action, world_drops.ACTION_ID, None)
        preserve = attack_id == world_drops.PRESERVE
        require(attack_id is None or (preserve and AP in hero and world_drops.can_preserve(projected)),
                rule_codes.INVALID_ATTACK, "이 전투에서 사용할 수 없는 공격입니다.")
        cost = world_drops.PRESERVE_COST if preserve else basic_attack_cost(projected)
        require(AP not in hero or hero[AP] >= cost, rule_codes.INSUFFICIENT_AP, "행동력이 부족합니다.")
        target = next((u for u in units if u[SIDE] == ENEMY_SIDE and u[ID] == action.targetId and u[HP] > 0), None)
        require(target and in_range(hero, hero[POSITION], target), rule_codes.OUT_OF_RANGE, "공격 대상을 확인하세요.")
        return ActionPlan(fixed_cost=cost, target_index=units.index(target), preserve=preserve)
    if action.type == escort_ai.GUARD:
        require(not hero.get(sword.POLICY), rule_codes.INVALID_ACTION, "사용 가능한 방어 액션을 선택하세요.")
        cost = guard_cost(projected)
        require(AP not in hero or hero[AP] >= cost, rule_codes.INSUFFICIENT_AP, "행동력이 부족합니다.")
        return ActionPlan(fixed_cost=cost)
    if action.type == game_states.ACTION_SKILL:
        skill = hero.get(SKILL_ACTIONS, {}).get(action.actionId)
        require(skill and AP in hero, rule_codes.SKILL_UNAVAILABLE, "장착 액션을 확인하세요.")
        require(hero[AP] >= skill[AP_COST], rule_codes.INSUFFICIENT_AP, "행동력이 부족합니다.")
        if action.actionId == sword.POINT:
            cell = action.position and action.position.model_dump()
            require(meets_skill_requirements(hero, action.actionId, skill) and cell in open_cells(projected, hero),
                    rule_codes.SKILL_UNAVAILABLE, "검끝을 겨눌 빈 인접 칸을 선택하세요.")
            return ActionPlan(cell=cell)
        target_id = hero[ID] if action.actionId in (*sword.GUARDS, *common.SELF_ACTIONS) and action.targetId is None else action.targetId
        rule = dict(actionId=action.actionId, targetId=target_id, condition=ALWAYS)
        choice = skill_choice(projected, hero, rule)
        require(choice, rule_codes.SKILL_UNAVAILABLE, "장착 액션, 행동력, 장비와 대상을 확인하세요.")
        secondary_index = None
        if action.actionId == sword.DOUBLE:
            cell = action.position and action.position.model_dump()
            options = sword.second_targets(projected, hero, choice[2])
            second = next((u for u in options if u[POSITION] == cell), None)
            require(second, rule_codes.SKILL_UNAVAILABLE, "직각 방향의 두 번째 적을 선택하세요.")
            secondary_index = units.index(second)
        return ActionPlan(target_index=units.index(choice[2]), secondary_index=secondary_index)
    if action.type == MOVE_ACTION:
        require(AP not in hero or hero[AP] > 0, rule_codes.INSUFFICIENT_AP, "행동력이 부족합니다.")
        dest = action.position and action.position.model_dump()
        return ActionPlan(path=validated_path(projected, hero, dest))
    require(action.type in (escort_ai.END_TURN, game_states.SURRENDER_ACTION),
            rule_codes.INVALID_ACTION, "지원하지 않는 행동입니다.")
    return ActionPlan()


def turn(battle: dict, action: Action, data: dict) -> str | None:
    """검증한 행동을 적용하고 턴을 계속하거나 다음 행동자에게 넘긴다. 종료 시 전투 결과를 반환한다."""
    plan = prepare_action(battle, action)
    companions.restore_party(battle)
    clear_previous_guard(battle)
    if action.type == game_states.SURRENDER_ACTION:
        return game_states.BATTLE_SURRENDER

    hero = battle[UNITS][battle.get(ACTOR_INDEX, 0)]
    enemies = [u for u in battle[UNITS] if u[SIDE] == ENEMY_SIDE]
    battle_learning.start_action(battle, hero)
    ap_before = hero.get(AP)
    movement = None
    hit = {}
    target = battle[UNITS][plan.target_index] if plan.target_index is not None else None
    hit.update(intended=target)
    switching = action.type == battle_stance.ACTION
    if switching:
        hero[battle_stance.STANCE] = action.actionId
    elif action.type == escort_ai.GUARD:
        hero[GUARDING] = True
    elif action.type == game_states.ACTION_SKILL:
        skill = hero[SKILL_ACTIONS][action.actionId]
        secondary = battle[UNITS][plan.secondary_index] if plan.secondary_index is not None else None
        target = execute_skill(battle, hero, skill, target, action.actionId, hit=hit,
                               secondary=secondary, cell=plan.cell) or target
        movement = hit.pop(common.MOVE_RESULT, None)
    elif action.type == game_states.ACTION_ATTACK:
        target, multiplier = hit_target(battle, target)
        hit["damage"] = strike(battle, hero, target, target.get(GUARDING, False), multiplier,
                               preserve=plan.preserve, intended=hit["intended"])
    elif plan.path:
        movement = follow_path(battle, hero, plan.path, after_step=interrupt_step)
        release_broken_links(battle)
    # 이동은 걸음마다 정산해 확률 비용으로 음수 잔액도 가능하다.
    if AP in hero and plan.fixed_cost:
        hero[AP] = spend_ap(hero[AP], plan.fixed_cost)
    if target is not None or (action.type == game_states.ACTION_SKILL and action.actionId == sword.POINT):
        used = battle.setdefault(SKILL_USES, {}).setdefault(hero[ID], {})
        key = skill[SKILL_ID] if action.type == game_states.ACTION_SKILL else PHYSICAL_ACTIVITY
        used[key] = used.get(key, 0) + 1
    closes_turn = action.type == game_states.ACTION_SKILL and action.actionId in (*sword.FINISHERS, *common.SELF_ACTIONS)
    victim = battle[UNITS].index(target) if target is not None and not closes_turn else None
    hp_before_effects = hero[HP]
    action_id = action.actionId if switching or action.type == game_states.ACTION_SKILL else None
    record_action(battle, battle.get(ACTOR_INDEX, 0), action.type, victim, movement=movement,
                  ap_before=ap_before if action.type != escort_ai.END_TURN else None,
                  action_id=world_drops.PRESERVE if plan.preserve else action_id, **hit)
    if hero[HP] < hp_before_effects and HP_OFFSET not in hero and len(battle.get("participants", [])) <= 1:
        current = read_health_hundredths(data)
        loss = damage_loss(current, hp_before_effects - hero[HP])
        write_health_hundredths(data, current - loss, max(1, data[HP] + 1))
    if switching and hero[HP] and any(u[HP] for u in enemies):
        battle[CONTINUING_TURN] = True
        return None
    if (hero[HP] and not closes_turn
            and not getattr(action, "endTurn", True) and action.type in (MOVE_ACTION, game_states.ACTION_ATTACK, game_states.ACTION_SKILL)
            and hero.get(AP, 0) > 0 and any(u["hp"] for u in enemies)):
        battle[CONTINUING_TURN] = True
        write_health_hundredths(data, exact_hp(hero), hero["maxHp"])
        return None
    support_magic.end_turn(hero)
    battle.pop(CONTINUING_TURN, None)
    if len(battle.get("participants", [])) > 1:
        return party_turn_end(battle, enemies)
    for ally in battle["units"][1:]:
        if ally["side"] == ALLY_SIDE and ally["hp"]:
            recover_ap(ally, battle)
            while ally[HP]:
                before = ally.get(AP, 0)
                automatic_turn(battle, ally, enemies)
                if ally.get(AP, 0) <= 0 or ally[AP] >= before:
                    break
                if not escort_ai.continue_support_turn(ally, battle[SPECTATOR_ACTIONS][-1]):
                    break
            support_magic.end_turn(ally)
    if HP_OFFSET in hero:
        write_health_hundredths(data, exact_hp(hero), hero["maxHp"])
    if not any(u["hp"] for u in enemies):
        return game_states.BATTLE_WIN
    damage = 0
    allies = [u for u in battle["units"] if u["side"] == ALLY_SIDE]
    for enemy in enemies:
        if enemy["hp"] and hero["hp"]:
            recover_ap(enemy, battle)
            while hero["hp"] and enemy[HP]:
                before = enemy.get(AP, 0)
                damage += automatic_turn(battle, enemy, allies, action.type == escort_ai.GUARD)
                if not can_continue_enemy_turn(battle, enemy, before):
                    break
            support_magic.end_turn(enemy)
    if HP_OFFSET in hero:
        write_health_hundredths(data, exact_hp(hero), hero["maxHp"])
    elif damage:
        current = read_health_hundredths(data)
        health = current - damage_loss(current, damage)
        write_health_hundredths(data, health, max(1, data["hp"] + 1))
    recover_ap(hero, battle)
    battle[TURN_ID] += 1
    if hero[HP] and not any(u[HP] for u in enemies):
        return game_states.BATTLE_WIN
    return None if hero["hp"] else game_states.BATTLE_LOSS


def party_turn_end(battle, enemies):
    if not any(u["hp"] for u in enemies):
        return game_states.BATTLE_WIN
    allies = battle["units"][:len(battle["participants"])]
    battle[TURN_ID] += 1
    for index in range(battle[ACTOR_INDEX]+1, len(allies)):
        if allies[index]["hp"]:
            battle.update(actorIndex=index, roundStarted=True)
            return None
    for enemy in enemies:
        if not enemy["hp"]:
            continue
        recover_ap(enemy, battle)
        while enemy[HP] and any(u["hp"] for u in allies):
            before = enemy.get(AP, 0)
            automatic_turn(battle, enemy, allies)
            if not can_continue_enemy_turn(battle, enemy, before):
                break
        support_magic.end_turn(enemy)
    if not any(u["hp"] for u in allies):
        return game_states.BATTLE_LOSS
    if not any(u[HP] for u in enemies):
        return game_states.BATTLE_WIN
    battle.update(actorIndex=0, roundStarted=False)
    clear_previous_guard(battle)
    for unit in allies:
        if unit["hp"]:
            recover_ap(unit, battle)
    battle[ACTOR_INDEX] = next(i for i,u in enumerate(allies) if u["hp"])
    return None


def loot(battle: dict, outcome: str) -> dict:
    """쓰러진 적만 정산한다. 모든 재료 추첨이 끝난 뒤 전투에 추첨 이력을 남긴다."""
    drop = battle[DROPS]
    if DISSECTION_LEVEL in battle:
        species = next(unit[APPEARANCE] for unit in battle[UNITS] if unit[SIDE] == ENEMY_SIDE)
        policy = (battle[world_drops.SNAPSHOT][world_drops.POLICY]
                  if world_drops.SNAPSHOT in battle else hunt_drops.release()[4])
        if species in policy[hunt_drops.DIFFICULTY_BY_SPECIES]:
            drop = hunt_drops.adjusted(drop, species, battle[DISSECTION_LEVEL], policy=policy)
    draw = settlement_draw(battle, LOOT, secrets.randbelow)
    surrender = outcome == game_states.BATTLE_SURRENDER
    track_loss = surrender and world_drops.FINISHES in battle
    lost = {}
    coins, materials, rolls = 0, {}, []
    for unit in battle[UNITS]:
        if unit[SIDE] != ENEMY_SIDE or unit[HP]:
            continue
        try:
            preservation = world_drops.condition(battle, unit)
        except ValueError:
            raise RuleError(rule_codes.INVALID_BATTLE, "처치 기록을 확인할 때까지 정산을 보류합니다.") from None
        coins += drop[COINS]
        for item in drop[hunt_drops.MATERIALS]:
            roll, qty = hunt_drops.roll_material(
                item, surrendered=surrender and not track_loss, draw=draw,
            )
            key = item[hunt_drops.MATERIAL_ID]
            rolls.append(dict(unitId=unit[ID], materialId=key, roll=roll, quantity=qty))
            if world_drops.FINISHES in battle:
                rolls[-1].update(preservation=preservation, speciesId=unit[APPEARANCE])
            if track_loss:
                draws = [draw(hunt_drops.BASIS_POINTS) for _ in range(qty)]
                missing = sum(value < world_drops.LOSS_THRESHOLD for value in draws)
                qty -= missing
                rolls[-1].update(lossRolls=draws, quantity=qty)
                if missing:
                    lost[key] = lost.get(key, 0) + missing
            if qty:
                materials[key] = materials.get(key, 0) + qty
    battle[LOOT_ROLLS] = rolls
    result = dict(
        battleId=battle[ID],
        result=outcome,
        xp=0,
        coins=coins,
        materials=[dict(materialId=k, quantity=v) for k, v in materials.items()],
    )
    if track_loss:
        result[world_drops.LOST_MATERIALS] = [dict(materialId=k, quantity=v) for k, v in sorted(lost.items())]
    return result
