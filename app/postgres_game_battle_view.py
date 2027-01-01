"""저장 전투를 변경하지 않고 참가자의 전장과 행동 선택지를 구성한다."""
from app.longsword_identifiers import BATTLE_ACTION_LOADOUT
from app.domain import support_magic
from slime_engine.costs import BASIS_POINTS
from app.domain.story_regions import WORLD_SOURCE
from app.domain.battle_lighting import LIGHTING_KEYS
from app.domain.field_terrain import MOVEMENT_VERSION
from app.domain.battle_stats import ATTACK_VALUE, BASIC_ATTACK_AVAILABLE, DEFENSE_VALUE, hit_damage
from app.domain.battle_stats import HEALING, effective_healing, healing_power
from app.domain import common_actions as common
from app.domain import battle_stance, game_states, world_drops, world_mutations, swordplay as sword
from app.domain.battle_stats import POWER
from app.postgres_game_tactics import direct_melee_attack, open_cells, can_use_skill, skill_blocker, wind_path, wind_strike
from app.domain.battle_skills import DEFENSE_RATE, NAME, SKILL_ID, PROTECT, RALLY, SWAP, defense_rate
from app import rule_codes
from app.domain.action_points import (
    AP, AP_AFTER, AP_COST, MAX_AP, basic_attack_cost, guard_cost, EXPECTED_AP_COST, MAXIMUM_AP_COST, MINIMUM_AP_COST, RECOVERY_POLICY,
)

from app.story_companions import display_fields
from app.postgres_game_movement import BATTLEFIELD, MAX_REACHABLE_STEPS, TILES, movement_paths
from slime_engine.battlefield import EXPLICIT_LAYOUT, terrain_cells
from slime_engine.spawn import SPAWNS
from slime_engine.routes import path_cells
from app import story_duel
from app.battle_damage import DAMAGE_RANDOM
from slime_engine.combat import damage_bounds
from app.postgres_game_tactics import (
    ACTION_ID, ALWAYS, DAMAGE_EFFECTS, EFFECT, SKILL_ACTIONS, hit_target, next_turn_ap, skill_choice, skill_damage,
)
from slime_engine.geometry import cells_in_range, point
from slime_engine.targeting import ATTACK_RANGE, PROTECTED_BY_ID, PROTECTING_ID
from slime_engine.battle_routes import MOVED_STEPS, MOVEMENT_POLICY, PROGRESSIVE, movement_reserve, movement_surcharge, step_rule
from slime_engine.costs import BASE_COST, FollowUp, follow_up_availability
from app.domain.battle_footprint import APPEARANCE, ID, POSITION, UNITS
from app.field_monster_view import BEAST, MONSTER_TYPE_ID, monster_sprite_fields
from app.domain.battle_stats import HP
from slime_engine.spawn import SIDE


CELLS = "cells"
ENEMY = game_states.ENEMY_SIDE
ATTACKS = "attacks"
CONDITIONAL_ATTACKS = "conditionalAttacks"
ALLY = game_states.ALLY_SIDE
HUMAN = game_states.HUMAN_APPEARANCE
STORY_OPPONENT = "storyOpponent"


def enemy_name_fields(unit):
    """대본의 고유 이름을 우선하고 종 ID만 남은 저장 전투는 공개 원장에서 복원한다."""
    from app.monster_profiles import profiles

    species = unit.get("monsterTypeId") or unit.get("appearance")
    names = unit.get("nameTranslations")
    if not isinstance(names, dict):
        names = {}
    spec = {}
    if species and not unit.get("storyOpponent") and unit.get("appearance") != HUMAN:
        spec = profiles()[2].get(species, {})
    ko = names.get("ko")
    en = names.get("en")
    if not isinstance(ko, str) or not ko.strip():
        ko = spec.get("name")
    if not isinstance(en, str) or not en.strip():
        en = spec.get("englishName")
    if not ko and not en:
        return {}
    name = ko or unit.get("name") or en
    return dict(name=name, nameTranslations=dict(ko=name, en=en or name))


def battle_turn_order(units):
    """아군과 적이 각 진영의 저장 순서로 행동한다. 연출 인덱스가 참조하는 units는 유지한다."""
    return [unit["id"] for unit in sorted(units, key=lambda unit: unit["side"] != ALLY)]


def story_opponent_appearance(unit):
    """이전 전투는 시트 ID를 appearance에 저장했다."""
    sheet = unit.get("monsterTypeId") or unit.get("appearance")
    appearance = dict(appearance=BEAST if sheet == BEAST else HUMAN, sizeClass=unit.get("sizeClass") or "medium")
    if sheet and sheet != HUMAN:
        appearance["monsterTypeId"] = sheet
    return appearance


def client_field(board):
    field = {key: board[key] for key in (
        "id", "name", "columns", "rows", "elevations", MOVEMENT_VERSION,
        *SPAWNS.values(), "blocked", "environment", CELLS, "ramps",
        "objects", "groundDecals", "cliffOverrides", "cliffTextureKey", "groundOverrides",
        "sourceMapId", "selection", *LIGHTING_KEYS,
    ) if key in board}
    field.update(version=str(board.get("version", board.get("costVersion", 1))),
                 renderKind="battle", obstacleLayout=EXPLICIT_LAYOUT)
    if TILES in board:
        field[CELLS] = [dict(column=x, row=y, terrain=tile) for x, y, tile in terrain_cells(board[TILES])]
    field["bridges"] = []
    for index, cells in enumerate(board.get("bridges", [])):
        if isinstance(cells, dict):
            field["bridges"].append(cells)
        elif len(cells) >= 2:
            x, y = point(cells[len(cells)//2])
            field["bridges"].append(dict(id=f"bridge-{index}", start=cells[0], end=cells[-1],
                                         elevation=board["elevations"][y][x], material="timber"))
    return field


INTENDED_TARGET_ID = "intendedTargetId"
ESCORT_EFFECTS = (PROTECT, RALLY, SWAP)


def action_log(battle):
    units = battle["units"]
    result = []
    for record in battle.get("spectatorActions", []):
        index = record.get("actorIndex")
        if type(index) is not int or not 0 <= index < len(units):
            continue
        entry = dict(unitId=units[index]["id"], action=record["action"], turnId=record["turnId"])
        presentation = record.get("presentation", {})
        target = presentation.get("targetIndex")
        if type(target) is int and 0 <= target < len(units):
            entry["targetId"] = units[target]["id"]
        if "sequence" in presentation:
            entry["executionId"] = f'{battle["id"]}:{presentation["sequence"]}'
        # 행동자의 저장 스킬을 사용해 이전 전투 기록에도 호위 효과를 표시한다.
        if entry["action"] == game_states.ACTION_SKILL:
            skill = units[index].get(SKILL_ACTIONS, {}).get(record.get(ACTION_ID), {})
            if skill.get(EFFECT) in ESCORT_EFFECTS:
                entry.update(escortEffect=skill[EFFECT])
        for key in (AP_COST, AP_AFTER, "at", "damage", ACTION_ID, INTENDED_TARGET_ID, "healing", "targetHp",
                    "origin", "path", "pathFacings", "position", "facing", "movementStopped"):
            if key in record:
                entry[key] = record[key]
        if "targetHealthDepleted" in record and "targetId" in entry and "executionId" in entry:
            hit = dict(id=entry["executionId"] + ":0", targetId=entry["targetId"], outcome="hit",
                       damage=record["damage"], targetHealthDepleted=record["targetHealthDepleted"])
            entry.update(presentationVersion=1, presentationHits=[hit])
        result.append(entry)
    return result


def attach_final_action(result, battle, outcome):
    """정산 후 전장 대신 전달할 실제 결정타만 선택한다."""
    if outcome not in (game_states.BATTLE_WIN, game_states.BATTLE_LOSS) or not battle.get("spectatorActions"):
        return
    defeated = "enemy" if outcome == game_states.BATTLE_WIN else "ally"
    sides = {unit["id"]: unit["side"] for unit in battle.get("units", [])}
    for action in reversed(action_log(battle)):
        if (sides.get(action.get("targetId")) == defeated
                and any(hit["targetHealthDepleted"] for hit in action.get("presentationHits", []))):
            result["finalAction"] = action
            return


def legacy_final_action(battle, outcome):
    """종료 시점과 직접 대조 가능한 마지막 타격만 복원한다."""
    units, records = battle.get("units"), battle.get("spectatorActions")
    if not isinstance(units, list) or not isinstance(records, list) or not records:
        return None
    record = records[-1]
    if not isinstance(record, dict) or record.get("action") not in ("ATTACK", "SKILL"):
        return None
    presentation = record.get("presentation")
    if not isinstance(presentation, dict) or presentation.get("outcomes") != ["hit"]:
        return None
    actor, target = record.get("actorIndex"), presentation.get("targetIndex")
    if any(type(i) is not int or not 0 <= i < len(units) for i in (actor, target)):
        return None
    if presentation.get("actorIndex") != actor or record.get("targetHealthDepleted", True) is not True:
        return None
    sequence = presentation.get("sequence")
    if type(sequence) is not int or sequence < 0 or battle.get("actionCount") != sequence + 1:
        return None
    if any(type(record.get(k)) is not int or record[k] <= 0 for k in ("turnId", "damage")):
        return None
    source, victim = units[actor], units[target]
    if not all(isinstance(u, dict) and isinstance(u.get("id"), str) and u["id"] for u in (source, victim)):
        return None
    sides = ("ally", "enemy") if outcome == game_states.BATTLE_WIN else ("enemy", "ally")
    if (source.get("side"), victim.get("side")) != sides or victim.get("hp") != 0:
        return None
    hit = {k: record[k] for k in ("action", "turnId", "actorIndex", "damage", "presentation")}
    if AP_COST in record and AP_AFTER in record:
        hit.update(apCost=record[AP_COST], apAfter=record[AP_AFTER])
    if isinstance(record.get("actionId"), str):
        hit["actionId"] = record["actionId"]
    hit["targetHealthDepleted"] = True
    if victim["side"] == ALLY:
        hit["targetHp"] = 0
    return action_log(dict(id=battle["id"], units=units, spectatorActions=[hit]))[0]


def restore_result(result, battle, player_id):
    """현재 대본 위치가 아닌 해당 참가자의 종료 전투로 누락 필드만 보완한다."""
    participants = battle.get("participants")
    outcome = result.get("result")
    if (not isinstance(participants, list) or player_id not in participants
            or battle.get("status") != game_states.BATTLE_FINISHED or battle.get("id") != result.get("battleId")
            or outcome not in (game_states.BATTLE_WIN, game_states.BATTLE_LOSS, game_states.BATTLE_SURRENDER) or battle.get("result") != outcome):
        return
    scene = battle.get("storySceneId")
    if result.get("storySceneId", scene) != scene:
        return
    if isinstance(scene, str) and scene:
        result.setdefault("storySceneId", scene)
    if outcome != game_states.BATTLE_SURRENDER and "finalAction" not in result:
        final = legacy_final_action(battle, outcome)
        if final:
            result["finalAction"] = final


def basic_options(battle, actor, origin, *, preserve=False):
    """선택할 대상은 사거리로 정하고 피해는 대신 맞는 호위자의 방어 상태까지 반영한다."""
    if not actor.get(BASIC_ATTACK_AVAILABLE, True):
        return [], []
    near, far = actor[ATTACK_RANGE]
    cells = cells_in_range(origin, battle[BATTLEFIELD], near, far)
    coordinates = set(map(point, cells))
    attacks = []
    for target in battle[UNITS]:
        if target[SIDE] != ENEMY or target[HP] <= 0 or point(target[POSITION]) not in coordinates:
            continue
        actual, multiplier = hit_target(battle, target)
        maximum = hit_damage(actor[ATTACK_VALUE], actual[DEFENSE_VALUE], sword.guard_value(actual),
                             defense_multiplier=multiplier)
        maximum = battle_stance.basic_damage(actor, actual, maximum, preserve=preserve)
        if direct_melee_attack(actor) and actual is target:
            maximum = common.melee_limit(actual, maximum, sword.guard_value(actual))
        bounds = damage_bounds(maximum, maximum > 0 and DAMAGE_RANDOM in battle)
        cost = world_drops.PRESERVE_COST if preserve else basic_attack_cost(battle)
        option = dict(targetId=target[ID], apCost=cost,
                      damage=support_magic.reduced_damage(actor, actual, world_mutations.hardened_damage(actual, bounds.maximum)),
                      minimumDamage=support_magic.reduced_damage(actor, actual, world_mutations.hardened_damage(actual, bounds.minimum)))
        if actual is not target:
            option.update(actualTargetId=actual[ID])
        attacks.append(option)
    return cells, attacks


def skill_options(battle: dict, actor: dict) -> list[dict]:
    """지원 동작의 피해는 0이다. 회복은 기존 위력과 최대 HP를 반영한 실제 증가량을 함께 제공한다."""
    result = []
    for key, skill in actor.get(SKILL_ACTIONS, {}).items():
        if key in (*sword.GUARDS, sword.POINT):
            continue
        targets = []
        for unit in battle[UNITS]:
            if not skill_choice(battle, actor, dict(actionId=key, targetId=unit[ID], condition=ALWAYS)):
                continue
            option = dict(targetId=unit[ID], damage=0)
            preview_skill = skill
            if key == sword.WIND_PATH:
                cells, victims = wind_path(battle, actor, unit)
                option.update(affectedCells=cells, affectedTargetIds=[victim[ID] for victim in victims])
                preview_skill = wind_strike(skill, victims)
            if key == sword.DOUBLE:
                option.update(secondTargetIds=[u[ID] for u in sword.second_targets(battle, actor, unit)])
            if skill[EFFECT] in DAMAGE_EFFECTS or key in sword.COUNTERS:
                actual, multiplier = hit_target(battle, unit)
                maximum = skill_damage(actor, preview_skill, actual, multiplier, intended=unit)
                if direct_melee_attack(actor, skill, key):
                    maximum = common.melee_limit(actual, maximum, sword.guard_value(actual))
                bounds = damage_bounds(maximum, maximum > 0 and DAMAGE_RANDOM in battle)
                option.update(actualTargetId=actual[ID],
                              damage=support_magic.reduced_damage(actor, actual, world_mutations.hardened_damage(actual, bounds.maximum)),
                              minimumDamage=support_magic.reduced_damage(actor, actual, world_mutations.hardened_damage(actual, bounds.minimum)))
            elif skill[EFFECT] == HEALING:
                option.update(healing=healing_power(actor, skill),
                              effectiveHealingHundredths=effective_healing(actor, skill, unit))
            elif skill[EFFECT] in support_magic.EFFECTS:
                option[skill[EFFECT]] = skill[POWER] // BASIS_POINTS
            elif key not in common.SELF_ACTIONS:
                option.update(escortEffect=skill[EFFECT])
            targets.append(option)
        entry = dict(actionId=key, skillId=skill[SKILL_ID], name=skill.get(NAME) or key,
                     effect=skill[EFFECT], apCost=skill[AP_COST], targets=targets)
        blocker = skill_blocker(actor, key, skill, actor[AP], has_target=bool(targets))
        if blocker:
            entry.update(unavailableReason=blocker.value)
        if key in sword.COUNTERS and skill.get(sword.REST_AFTER_PARRY):
            entry.update(restTurns=1)
        if skill[EFFECT] in DAMAGE_EFFECTS:
            entry[DEFENSE_RATE] = defense_rate(skill)
        result.append(entry)
    return result


def stance_options(battle, actor):
    """현재 위치에서 전환 직후 가능한 일반·보존 타격의 피해 범위를 사본으로 계산한다."""
    remaining = actor[AP] - battle_stance.COST
    result = []
    for choice, outgoing in battle_stance.OUTGOING.items():
        if not battle_stance.can_switch(battle, actor, choice):
            continue
        projected = dict(actor, stance=choice)
        normal = basic_options(battle, projected, actor[POSITION])[1] if remaining >= basic_attack_cost(battle) else []
        preserve = []
        if remaining >= world_drops.PRESERVE_COST and world_drops.can_preserve(battle):
            preserve = basic_options(battle, projected, actor[POSITION], preserve=True)[1]
        result.append(dict(actionId=choice, outgoing=outgoing, incoming=battle_stance.INCOMING[choice],
                           apAfter=remaining, attacks=normal, preserveAttacks=preserve))
    return result


def player_tactics(battle, actor, viewer, options, *, arrivals=None):
    enabled = (battle["status"] == game_states.BATTLE_ACTIVE and actor["hp"] > 0
               and actor["id"] in battle["participants"] and viewer in (None, actor["id"]))
    tactics = dict(canAct=enabled, moves=[], attacks=[], attackRange=[], skillActions=[])
    attack_cost = basic_attack_cost(battle)
    if AP in actor:
        tactics.update(guardApCost=guard_cost(battle), basicAttackApCost=attack_cost)
    board = battle[BATTLEFIELD]
    progressive = AP in actor and board.get(MOVEMENT_POLICY) == PROGRESSIVE
    moved = actor.get(MOVED_STEPS, 0)
    if progressive:
        tactics.update(movedSteps=moved, nextMoveExtra=movement_surcharge(board, moved))
    defense_cost = guard_cost(battle) if progressive else None
    if actor.get(sword.POLICY):
        defense_cost = None
        tactics.update(skillDefense=True)
        key = sword.preferred_guard(actor)
        if key:
            guard = actor[SKILL_ACTIONS][key]
            defense_cost = guard[AP_COST]
            tactics.update(guardActionId=key, guardApCost=guard[AP_COST], guardReduction=guard[POWER])
        watch = actor[SKILL_ACTIONS].get(sword.POINT)
        if enabled and watch and can_use_skill(actor, sword.POINT, watch, actor[AP]):
            tactics.update(pointActionId=sword.POINT, pointCells=open_cells(battle, actor), pointApCost=watch[AP_COST])
    if not enabled:
        return tactics
    if world_drops.FINISHES in battle and AP in actor:
        tactics.update(stance=actor.get(battle_stance.STANCE, battle_stance.NEUTRAL),
                       stanceCost=battle_stance.COST, stanceOptions=stance_options(battle, actor))
    cells, attacks = basic_options(battle, actor, actor["position"])
    tactics["attackRange"] = cells
    if actor.get(AP, attack_cost) >= attack_cost:
        tactics["attacks"] = attacks
    elif actor.get(BASIC_ATTACK_AVAILABLE, True):
        tactics["attackBlocker"] = rule_codes.INSUFFICIENT_AP
    if AP in actor and actor.get(BASIC_ATTACK_AVAILABLE, True) and world_drops.can_preserve(battle):
        snapshot = battle[world_drops.SNAPSHOT]
        cost = world_drops.PRESERVE_COST
        targets = basic_options(battle, actor, actor[POSITION], preserve=True)[1] if actor[AP] >= cost else []
        tactics.update(preserveStrike=dict(
            actionId=world_drops.PRESERVE, apCost=cost, targets=targets,
            preservation=world_drops.preserve_quality(battle), learned=snapshot["learned"],
            usable=snapshot["usable"], level=snapshot[world_drops.LEVEL_USED],
            maximumTooLow=actor[MAX_AP] < cost, insufficientAp=actor[AP] < cost,
        ))
    # 이 턴의 참가자에게만 전투 시작 때 저장한 편성 순서를 보낸다.
    if BATTLE_ACTION_LOADOUT in actor:
        tactics[BATTLE_ACTION_LOADOUT] = list(actor[BATTLE_ACTION_LOADOUT])
    tactics["skillActions"] = skill_options(battle, actor)
    if actor.get(AP, 1) <= 0:
        return tactics
    costs = {point(item["position"]): item for item in options}
    if arrivals is None:
        arrivals = movement_paths(battle, actor)
    for _, dest, path in arrivals:
        move = dict(costs.get(point(dest), {}))
        cells = path_cells(path)
        move.update(position=dest, path=cells, cost=len(path), attackRange=[], attacks=[])
        tactics["moves"].append(move)
        low, high = move.get(MINIMUM_AP_COST, len(path)), move.get(MAXIMUM_AP_COST, len(path))
        if AP in actor:
            # 경로 길이는 걸음 수다. 확률이 100%인 추가 비용도 기본 AP에는 합치지 않는다.
            if EXPECTED_AP_COST in move:
                move[AP_COST] = sum(step_rule(board, cell, i)[BASE_COST] for i, cell in enumerate(path, moved))
            else:
                move[AP_COST] = low
        if MAX_REACHABLE_STEPS in move:
            continue
        if progressive and actor.get(BASIC_ATTACK_AVAILABLE, True):
            move.update(apReserve=movement_reserve(actor[AP], low, high, attack_cost, defense_cost))
        move["attackRange"], targets = basic_options(battle, actor, dest)
        if AP in actor:
            if low == high:
                move[AP_AFTER] = actor[AP] - low
            availability = follow_up_availability(actor[AP], low, high, attack_cost)
            if availability is FollowUp.GUARANTEED:
                move[ATTACKS] = targets
            elif availability is FollowUp.CONDITIONAL:
                move[CONDITIONAL_ATTACKS] = targets
    return tactics


def add_client_fields(view, battle, viewer, player_name, *, arrivals=None):
    board = battle["battlefield"]
    index = battle.get("actorIndex", 0)
    actor = battle["units"][index]
    order = battle_turn_order(battle["units"])
    log = action_log(battle)
    actions = {entry["action"] for entry in log if entry["turnId"] == battle["turnId"]
               and entry["unitId"] == actor["id"]}
    view.update(field=client_field(board), blocked=board.get("blocked", []), log=log,
                logOffset=max(0, battle.get("actionCount", 0) - len(log)),
                participants=battle["participants"], order=order,
                index=order.index(actor["id"]), round=battle.get("round", battle["turnId"]),
                deadline=battle.get("deadline"), absoluteDeadline=battle.get("absoluteDeadline"),
                moved="MOVE" in actions, acted=bool(actions & {"ATTACK", "SKILL"}),
                tactics=player_tactics(battle, actor, viewer, view.get("movementOptions", []), arrivals=arrivals))
    if AP in actor and MAX_AP in actor:
        view["rulesVersion"] = "1.4.0"
    for key in ("storySceneId", RECOVERY_POLICY):
        if key in battle:
            view[key] = battle[key]
    for unit, raw in zip(view["units"], battle["units"], strict=True):
        ally = raw["side"] == ALLY
        if ally and WORLD_SOURCE in raw:
            unit[WORLD_SOURCE] = raw[WORLD_SOURCE]
        if ally and raw.get("storyCompanion"):
            unit.update(display_fields(raw))
        if not ally and raw.get(STORY_OPPONENT):
            unit.update(story_opponent_appearance(raw))
        name = player_name if raw["id"] == viewer else None
        unit.update(name=raw.get("name") or name or ("아군" if ally else raw.get("appearance") or "적"),
                    owner=raw.get("owner", raw["id"] if ally else None),
                    guard=bool(sword.guard_value(raw)), maxHp=raw.get("maxHp", max(1, raw["hp"])))
        if not ally:
            unit.update(enemy_name_fields(raw))
            if not raw.get(STORY_OPPONENT):
                unit.update(monster_sprite_fields(raw.get(MONSTER_TYPE_ID) or raw.get(APPEARANCE)))
        for key in (story_duel.WARD, story_duel.SWARM, story_duel.DANGER, "storyOpponent",
                    PROTECTING_ID, PROTECTED_BY_ID, "facing", BASIC_ATTACK_AVAILABLE):
            if key in raw:
                unit[key] = raw[key]
        if ally and AP in raw and MAX_AP in raw:
            unit.update(nextTurnAp=next_turn_ap(raw, battle))
        if ally:
            for key in ("attack", "defense", "speed", "move"):
                if key in raw:
                    unit[key] = raw[key]
