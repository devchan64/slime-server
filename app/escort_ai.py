"""전투에 저장된 사거리·스킬·지형만으로 호위자의 다음 한 행동을 예측한다."""
from app.domain import battle_priorities, swordplay as sword
from app.domain.battle_priorities import escort_priority as escort_priority
from app.domain.game_states import ACTION_ATTACK as ATTACK, ACTION_MOVE as MOVE, ACTION_END_TURN as END_TURN
from app.domain.action_points import AP, AP_COST, MAX_AP, ATTACK_COST, GUARD_COST, basic_attack_cost, guard_cost, next_turn_ap
from app.domain.battle_stats import BASIC_ATTACK_AVAILABLE
from app.domain.battle_stats import ATTACK_VALUE, DEFENSE_VALUE, GUARDING, hit_damage
from app.domain.battle_stats import exact_hp, health_ratio
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from fractions import Fraction
from functools import partial

from app.guard_links import INTERCEPT_DEFENSE_MULTIPLIER, PROTECT, RALLY, SWAP
from slime_engine.targeting import PROTECTED_BY_ID, PROTECTING_ID
from app import story_companions as companions
from app.postgres_game_movement import MOVEMENT_RANDOM, approach, attack_approach, movement_paths, routes
from slime_engine.battle_routes import MOVED_STEPS, AP_COSTS, reachable_steps
from app.battle_damage import DAMAGE_RANDOM
from app.postgres_game_tactics import (
    ALWAYS, DAMAGE_EFFECTS, EFFECT, HALF_HEALTH, SKILL_ACTIONS, automatic_healing, can_use_skill, skill_choice, skill_damage,
)
from slime_engine.geometry import BLOCKED, cells_in_range, grid_distance, within_range
from slime_engine.escort import (
    DamageCaps, Forecast, GuardRisks, attacks_in_range, guard_risks, guard_step,
    interception_step, threat_count, threatened_allies,
)
from slime_engine.targeting import ATTACK_RANGE, in_attack_range, skill_range
from app.domain.battle_footprint import BATTLEFIELD, ID, POSITION, UNITS
from slime_engine.health import HP_SCALE
from slime_engine.combat import Risk as Risk, damage_risk as damage_risk

GUARD = "GUARD"
FORMATION_DISTANCE = 2
SWAP_HEALTH_LIMIT = Fraction(3, 4)
KNOCKOUT_LIMIT = Fraction(1, 2)
MOVE_DISTANCE = "move"


@dataclass(frozen=True)
class EscortStep:
    position: dict


def gap(a, b):
    return grid_distance(a, b)


def forecast_enemy_ap(enemy: dict, battle: dict | None) -> int | None:
    """적 행동 직전의 회복을 예측한다. 잔액이 없는 구 사본은 기존 최대치 추정을 유지한다."""
    if battle is not None and AP in enemy and MAX_AP in enemy:
        return next_turn_ap(enemy, battle)
    return enemy.get(MAX_AP)


def attack_options(enemy, *, attack_ap=ATTACK_COST, battle=None):
    """AP 정보가 전혀 없는 구 사본은 기본 공격만 비용 제한 없이 고려한다."""
    budget = forecast_enemy_ap(enemy, battle)
    if battle is not None:
        attack_ap = basic_attack_cost(battle)
    if (enemy.get(BASIC_ATTACK_AVAILABLE, True) and (budget is None or budget >= attack_ap)
            and enemy.get(ATTACK_RANGE) and ATTACK_VALUE in enemy):
        yield (*enemy[ATTACK_RANGE], None)
    if budget is None:
        return
    for key, skill in enemy.get(SKILL_ACTIONS, {}).items():
        if skill[EFFECT] not in DAMAGE_EFFECTS or not can_use_skill(enemy, key, skill, budget):
            continue
        yield (*skill_range(skill), skill)


def damage_cap(enemy, options, victim, multiplier, *, intended=None):
    """사거리와 거리별 위력은 공격 대상, 방어력과 방어 태세는 실제 피격자 기준이다."""
    if intended is None:
        intended = victim
    maximum = 0
    for _, _, skill in attacks_in_range(enemy, options, intended[POSITION]):
        if skill:
            damage = skill_damage(enemy, skill, victim, multiplier, intended=intended)
        else:
            damage = hit_damage(enemy[ATTACK_VALUE], victim[DEFENSE_VALUE], sword.guard_value(victim),
                                defense_multiplier=multiplier)
        maximum = max(maximum, damage)
    return maximum


def forecast_guard_risks(
    enemies: Iterable[Forecast], target: dict, randomized: bool, protected: dict | None = None,
) -> GuardRisks:
    """동일한 방어 태세에서 직접 피격과 대신 피격의 상한을 적마다 한 번씩 평가한다."""
    attacks = []
    for enemy, options in enemies:
        direct = damage_cap(enemy, options, target, 1)
        intercepted = 0
        if protected:
            intercepted = damage_cap(enemy, options, target, INTERCEPT_DEFENSE_MULTIPLIER, intended=protected)
        attacks.append(DamageCaps(direct, intercepted))
    return guard_risks(attacks, exact_hp(target), randomized)


def incoming_risk(enemies, target, randomized, protected=None) -> Risk:
    """보호 대상이 없으면 직접 피격 위험만 반환한다."""
    return forecast_guard_risks(enemies, target, randomized, protected).protecting


def raon_contact(actor, ally, enemies, randomized, swap, protect, *, guard_ap=GUARD_COST):
    """라온이 교대 후 생존할 수 있는지 먼저 확인하고, 교대가 불리하면 보호를 검토한다."""
    original = incoming_risk(enemies, ally, randomized)
    ally_health = health_ratio(ally)
    wounded = ally_health <= HALF_HEALTH
    if swap:
        guard = actor[AP] >= swap[1][AP_COST] + guard_ap
        if wounded or (guard and ally_health <= SWAP_HEALTH_LIMIT):
            safe = dict(ally, position=actor[POSITION])
            exposed = dict(actor, position=ally[POSITION], guard=guard)
            ally_after = incoming_risk(enemies, safe, randomized)
            actor_after = incoming_risk(enemies, exposed, randomized)
            can_hold = wounded or actor_after.expected * 4 * HP_SCALE <= exact_hp(actor)
            if (
                can_hold and ally_after.expected * 2 < original.expected
                and ally_after.knockout <= original.knockout
                and actor_after.knockout <= original.knockout
                and actor_after.knockout < KNOCKOUT_LIMIT
            ):
                return swap
    if protect:
        defender = dict(actor, guard=actor[AP] >= protect[1][AP_COST] + guard_ap)
        direct, protecting = forecast_guard_risks(enemies, defender, randomized, ally)
        extra_damage = protecting.expected - direct.expected
        worthwhile = wounded or extra_damage <= original.expected + int(defender[GUARDING])
        if protecting.knockout < KNOCKOUT_LIMIT and (
            protecting.knockout < original.knockout
            or (protecting.knockout <= original.knockout + direct.knockout and worthwhile)
        ):
            return protect
    return None


def approach_ally(
    battle: dict, actor: dict, ally: dict, protection_id: str, threats: Callable[[dict], int],
) -> EscortStep | None:
    """인접 칸에서 보호가 가능하고 최대 이동 비용을 내도 방어할 수 있을 때만 접근한다."""
    skill = actor[SKILL_ACTIONS][protection_id]
    if not can_use_skill(actor, protection_id, skill, actor[AP]) or not within_range(1, *skill_range(skill)):
        return None
    budget = actor[AP] - skill[AP_COST] - guard_cost(battle)
    if budget < 1 or gap(actor[POSITION], ally[POSITION]) > budget + 1:
        return None
    candidates = routes(battle, actor, limit=budget, conservative=True)
    step = guard_step(
        candidates, ally, battle[BATTLEFIELD], budget_ap=budget, threats=threats,
        order=battle_priorities.guard_route,
    )
    return EscortStep(step) if step is not None else None


def healing_choice(battle, actor, allies):
    return automatic_healing(battle, actor, [actor, *allies], actor[SKILL_ACTIONS])


def follow_leader(battle, actor, leader, rally):
    """방어 지휘가 닿지 않으면 지형 비용이 가장 낮은 경로로 한 칸씩 따라간다."""
    if actor[AP] <= 0:
        return None
    interval = skill_range(actor[SKILL_ACTIONS][rally])
    if gap(actor[POSITION], leader[POSITION]) <= interval[1]:
        return None
    plan = approach(battle, actor, [leader], [interval])
    return EscortStep(plan[2]) if plan and plan[2] else None


def escort_choice(battle, actor, allies, enemies, actions, raon):
    attack_ap = basic_attack_cost(battle)
    forecasts = [(unit, list(attack_options(unit, battle=battle))) for unit in enemies]
    threats = partial(threat_count, forecasts)

    def available(effect, ally):
        if effect in actions:
            key = actions[effect]
            return skill_choice(battle, actor, dict(actionId=key, condition=ALWAYS, targetId=ally[ID]))
        return None

    healthy = health_ratio(actor) > HALF_HEALTH
    can_attack = actor[AP] >= attack_ap and actor.get(BASIC_ATTACK_AVAILABLE, True) and any(
        in_attack_range(actor, actor[POSITION], enemy) for enemy in enemies
    )
    candidates = threatened_allies(allies, threats=threats, health_ratio=health_ratio, priority=escort_priority)
    leader = battle[UNITS][0]
    if raon and RALLY in actions and leader in allies:
        # 주인공이 먼저 전진한 경우 피격 전부터 지휘 사거리를 유지한다.
        candidates.sort(key=lambda candidate: candidate.unit is not leader)
        if not candidates or candidates[0].unit is leader:
            step = follow_leader(battle, actor, leader, actions[RALLY])
            if step:
                return step
    for candidate in candidates:
        ally = candidate.unit
        wounded = candidate.health_ratio <= HALF_HEALTH
        urgent = wounded or candidate.threats > 1
        if not raon and not urgent and can_attack:
            continue
        protect = available(PROTECT, ally)
        if healthy and not actor.get(PROTECTED_BY_ID) and not ally.get(PROTECTING_ID):
            swap = available(SWAP, ally)
            if raon:
                contact = raon_contact(
                    actor, ally, forecasts, DAMAGE_RANDOM in battle, swap, protect, guard_ap=guard_cost(battle),
                )
            else:
                contact = swap if swap and wounded and not threats(actor[POSITION]) else protect
            if contact:
                return contact
            escort_leader = raon and ally is leader
            if (urgent or escort_leader) and not protect and PROTECT in actions:
                step = approach_ally(battle, actor, ally, actions[PROTECT], threats)
                if step:
                    return step
        if (raon and (protect or ally is leader)) or urgent or not healthy or not can_attack:
            rally = available(RALLY, ally)
            if rally:
                return rally
    return None


def rally_approach_board(battle, actor, allies, rally):
    """지휘 범위 안의 라온이 저지 직후 주인공에게 되돌아오지 않도록 경로 탐색만 제한한다."""
    leader = battle[UNITS][0]
    if not rally or leader not in allies:
        return battle
    radius = skill_range(actor[SKILL_ACTIONS][rally])[1]
    if gap(actor[POSITION], leader[POSITION]) > radius:
        return battle
    board = battle[BATTLEFIELD]
    boundary = cells_in_range(leader[POSITION], board, radius + 1, radius + 1)
    return {**battle, BATTLEFIELD: {**board, BLOCKED: [*board[BLOCKED], *boundary]}}


def interception(battle, actor, allies, enemies, *, rally=None):
    """아군 가까이 온 적을 우선 저지하고, 선제 이동 시 대형을 벗어나지 않는다."""
    if not actor.get(BASIC_ATTACK_AVAILABLE, True) or actor[AP] < basic_attack_cost(battle):
        return GUARD if actor[AP] >= guard_cost(battle) else END_TURN
    if any(in_attack_range(actor, actor[POSITION], enemy) for enemy in enemies):
        return ATTACK
    if not allies:
        return None

    formation = rally_approach_board(battle, actor, allies, rally)

    def approach_enemy(enemy: dict):
        options = [(actor[ATTACK_RANGE], basic_attack_cost(battle))]
        plan = attack_approach(formation, actor, [enemy], options)
        if plan or formation is battle:
            return plan
        # 원거리 적의 선제 저지는 지휘 범위 안에서 전진할 수 있는 동안만 허용한다.
        plan = attack_approach(battle, actor, [enemy], options)
        if plan and plan[2] in formation[BATTLEFIELD][BLOCKED]:
            return None
        return plan

    def movement_limit(enemy: dict) -> int:
        if MOVE_DISTANCE in enemy:
            return enemy[MOVE_DISTANCE]
        return max(0, forecast_enemy_ap(enemy, battle) or 0)

    def can_enter_formation(enemy: dict, limit: int) -> bool:
        """명시된 이동 거리와 구 전투는 기존 거리 판정을 유지한다. AP 전투는 도착 가능성도 확인한다."""
        board = battle[BATTLEFIELD]
        if MOVE_DISTANCE in enemy or MOVEMENT_RANDOM not in battle or AP_COSTS not in board:
            return True
        projected = {**enemy, AP: limit}
        projected.pop(MOVED_STEPS, None)
        for _, destination, path in movement_paths(battle, projected):
            if all(gap(destination, ally[POSITION]) > FORMATION_DISTANCE for ally in allies):
                continue
            # 마지막 칸의 초과 지출은 허용하되 중도 정지가 확정된 경로는 제외한다.
            if reachable_steps(board, path, limit) == len(path):
                return True
        return False

    step = interception_step(
        actor, allies, enemies, formation_distance=FORMATION_DISTANCE,
        movement=movement_limit,
        can_enter=can_enter_formation,
        approach=approach_enemy,
        order=battle_priorities.interception,
    )
    if step is not None:
        return EscortStep(step)
    return GUARD if actor[AP] >= guard_cost(battle) else END_TURN


def finished_escort(battle, actor, raon):
    """마지막 확정 행동을 사용해 자동 전투 재조회에서도 같은 턴에 다시 교대하지 않는다."""
    if actor.get(PROTECTING_ID):
        return True
    log = battle.get("spectatorActions")
    if not log:
        return False
    last = log[-1]
    if last.get("turnId") != battle["turnId"] or last.get("actorIndex") != battle["units"].index(actor):
        return False
    action = actor[SKILL_ACTIONS].get(last.get("actionId"), {})
    return action.get("skillId") == companions.ESCORT or (raon and last.get("action") == ATTACK)


def legacy_defender(battle, actor, allies, enemies):
    """호위 액션 없이 저장된 방어형은 기존처럼 주인공 근처로 복귀한다."""
    if not allies or not enemies:
        return None
    hero = battle["units"][0]
    target = min(enemies, key=lambda unit: gap(actor[POSITION], unit[POSITION]))
    if gap(actor[POSITION], target[POSITION]) <= 1 or gap(hero[POSITION], target[POSITION]) <= 2:
        return None
    if actor[AP] > 0 and gap(hero[POSITION], actor[POSITION]) > 1:
        plan = approach(battle, actor, [hero], [(1, 1)])
        if plan and plan[2]:
            return EscortStep(plan[2])
    return GUARD if actor[AP] >= guard_cost(battle) else END_TURN


def continue_support_turn(actor, last):
    """기본 대여 동료도 접근 후 호위를 재평가하고 호위 직후에는 방어 기회를 얻는다."""
    if last["action"] == GUARD or last.get("actionId") in sword.FINISHERS:
        return False
    if actor.get("automaticPattern") or actor.get("storyCompanion"):
        return True
    skills = actor.get(SKILL_ACTIONS, {})
    if last["action"] == MOVE:
        return any(skill["skillId"] == companions.ESCORT for skill in skills.values())
    return skills.get(last.get("actionId"), {}).get("skillId") == companions.ESCORT


def choose(battle, actor):
    """패턴이 없는 자동 플레이어·대여 동료·방어형 라온만 호위 전술을 사용한다."""
    if actor["side"] != companions.ALLY:
        return None
    raon = actor.get("storyCombatRole") == companions.DEFENDER
    if actor.get("storyCompanion") and not raon:
        return None
    actions = {a[EFFECT]: key for key, a in actor.get(SKILL_ACTIONS, {}).items()
               if a["skillId"] == companions.ESCORT}
    if not raon and not actions:
        return None
    living = [u for u in battle["units"] if u["hp"] and u[ID] != actor[ID]]
    allies = [u for u in living if u["side"] == actor["side"]]
    enemies = [u for u in living if u["side"] != actor["side"]]
    if not actions:
        return legacy_defender(battle, actor, allies, enemies)
    if finished_escort(battle, actor, raon):
        return GUARD if actor[AP] >= guard_cost(battle) else END_TURN
    if not raon:
        healing = healing_choice(battle, actor, allies)
        if healing:
            return healing
    choice = escort_choice(battle, actor, allies, enemies, actions, raon)
    if choice or not raon:
        return choice
    return interception(battle, actor, allies, enemies, rally=actions.get(RALLY))
