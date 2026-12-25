"""전투에 저장된 사거리·스킬·지형만으로 호위자의 다음 한 행동을 예측한다."""
from dataclasses import dataclass
from fractions import Fraction
from typing import NamedTuple
from itertools import accumulate
from math import prod

from app import story_companions as companions
from app.postgres_game_movement import SCALE, approach, routes
from app.postgres_game_tactics import adjacent, exact_hp, skill_choice, skill_damage
from app.postgres_game_world import distance, point
from slime_core.combat import resolve_hit_damage

HALF_HEALTH = Fraction(1, 2)
PROTECT = "protect"
SWAP = "swap_positions"
RALLY = "rally_guard"
HEALING = "healing"
DAMAGE_EFFECTS = frozenset(("physical_damage", "magic_damage", "physical_drain"))
ALWAYS = "ALWAYS"
MOVE = "MOVE"
ATTACK = "ATTACK"
END_TURN = "END_TURN"
GUARD = "GUARD"
ATTACK_COST = 3
GUARD_COST = 1
FORMATION_DISTANCE = 2


@dataclass(frozen=True)
class EscortStep:
    position: dict


class Risk(NamedTuple):
    expected: Fraction
    knockout: Fraction


def gap(a, b):
    return distance(point(a), point(b))


def health_ratio(unit):
    return Fraction(exact_hp(unit), unit["maxHp"] * 100)


def attack_options(enemy):
    """구 사본에서 사거리 정보가 없는 공격은 위협으로 추정하지 않는다."""
    if enemy.get("basicAttackAvailable", True) and enemy.get("range") and "attack" in enemy:
        yield (*enemy["range"], None)
    weapon = enemy.get("equipment", {}).get("slots", {}).get("main_hand")
    for skill in enemy.get("battleSkillActions", {}).values():
        if skill["effect"] not in DAMAGE_EFFECTS or skill["apCost"] > enemy.get("maxAp", 0):
            continue
        required = skill.get("requiredEquipment")
        if required and (not weapon or not weapon["currentDurability"] or weapon["category"] != required):
            continue
        if skill.get("requiresFeedingAnatomy") and not enemy.get("feedingAnatomy"):
            continue
        yield skill["minimumRange"], skill["maximumRange"], skill


def damage_risk(caps: list[int], hp: int, randomized: bool) -> Risk:
    # 각 적이 한 번씩 공격한다고 보고 생존하는 피해 합계의 경우의 수만 누적한다.
    if not randomized:
        return Risk(Fraction(sum(caps)), Fraction(sum(caps) >= hp))
    expected = Fraction(sum(caps) + len(caps), 2)
    if sum(caps) < hp or len(caps) >= hp:
        return Risk(expected, Fraction(len(caps) >= hp))
    counts = [1]
    for cap in caps:
        prefix = list(accumulate(counts, initial=0))
        counts = [prefix[min(i, len(counts))] - prefix[max(0, i - cap)]
                  for i in range(min(hp, len(counts) + cap))]
    return Risk(expected, 1 - Fraction(sum(counts), prod(caps)))


def damage_cap(enemy, options, victim, multiplier):
    separation = gap(enemy["position"], victim["position"])
    maximum = 0
    for low, high, skill in options:
        if not low <= separation <= high:
            continue
        if skill:
            damage = skill_damage(enemy, skill, victim, multiplier)
        else:
            damage = resolve_hit_damage(
                enemy["attack"], victim["defense"] * multiplier, victim.get("guard", False),
                minimum_damage=1, guard_divisor=2,
            )
        maximum = max(maximum, damage)
    return maximum


def incoming_risk(enemies, target, randomized, protected=None):
    """한 적은 직접 공격과 대신 받는 공격 중 큰 피해로 한 번만 센다."""
    caps = []
    for enemy, options in enemies:
        cap = damage_cap(enemy, options, target, 1)
        if protected:
            intercept = dict(target, position=protected["position"])
            cap = max(cap, damage_cap(enemy, options, intercept, 2))
        if cap:
            caps.append(cap)
    return damage_risk(caps, (exact_hp(target) + 99) // 100, randomized)


def raon_contact(actor, ally, enemies, randomized, swap, protect):
    expected, danger = incoming_risk(enemies, ally, randomized)
    wounded = health_ratio(ally) <= HALF_HEALTH
    if swap:
        guard = actor["ap"] > swap[1]["apCost"]
        if wounded or (guard and health_ratio(ally) <= Fraction(3, 4)):
            safe = dict(ally, position=actor["position"])
            exposed = dict(actor, position=ally["position"], guard=guard)
            safe_damage, safe_risk = incoming_risk(enemies, safe, randomized)
            cost, risk = incoming_risk(enemies, exposed, randomized)
            can_hold = wounded or cost * 400 <= exact_hp(actor)
            if can_hold and safe_damage * 2 < expected and safe_risk <= danger and risk <= danger and risk < HALF_HEALTH:
                return swap
    if protect:
        defender = dict(actor, guard=actor["ap"] > protect[1]["apCost"])
        burden, risk = incoming_risk(enemies, defender, randomized, ally)
        direct, direct_risk = incoming_risk(enemies, defender, randomized)
        worthwhile = wounded or burden - direct <= expected + int(defender["guard"])
        if risk < HALF_HEALTH and (risk < danger or (risk <= danger + direct_risk and worthwhile)):
            return protect
    return None


def approach_ally(battle, actor, ally, protection_cost, threat_count):
    """확률 지형의 최대 비용을 내도 보호와 방어가 가능한 경로의 첫 칸만 반환한다."""
    budget = actor["ap"] - protection_cost - GUARD_COST
    if budget < 1 or gap(actor["position"], ally["position"]) > budget + 1:
        return None
    choices = []
    for cost, pos, path in routes(battle, actor, limit=budget, conservative=True):
        if cost > budget * SCALE:
            break
        if path and adjacent(battle, dict(actor, position=pos), ally):
            choices.append((threat_count(pos), cost, len(path), pos["row"], pos["column"], path[0]))
    if choices:
        x, y = min(choices)[-1]
        return EscortStep(dict(column=x, row=y))
    return None


def healing_choice(battle, actor, allies):
    choices = []
    for key, skill in actor["battleSkillActions"].items():
        if skill["effect"] != HEALING:
            continue
        for unit in [actor, *allies]:
            if health_ratio(unit) > HALF_HEALTH:
                continue
            choice = skill_choice(battle, actor, dict(actionId=key, condition=ALWAYS, targetId=unit["id"]))
            if choice:
                amount = actor["spiritHundredths"] * skill["powerBasisPoints"] // 10000
                restored = min(unit["maxHp"] * 100 - exact_hp(unit), amount)
                choices.append((-restored, skill["apCost"], unit["id"], key, choice))
    return min(choices)[-1] if choices else None


def escort_choice(battle, actor, allies, enemies, actions, raon):
    forecasts = [(unit, list(attack_options(unit))) for unit in enemies]

    def threats(position):
        count = 0
        for enemy, options in forecasts:
            separation = gap(enemy["position"], position)
            if any(low <= separation <= high for low, high, _ in options):
                count += 1
        return count

    def available(effect, ally):
        if effect in actions:
            key = actions[effect]
            return skill_choice(battle, actor, dict(actionId=key, condition=ALWAYS, targetId=ally["id"]))
        return None

    healthy = health_ratio(actor) > HALF_HEALTH
    near, far = actor["range"]
    can_attack = actor.get("basicAttackAvailable", True) and any(
        near <= gap(actor["position"], enemy["position"]) <= far for enemy in enemies
    )
    targets = [u for u in allies if not u.get("protectedById") and threats(u["position"])]
    for ally in sorted(targets, key=lambda u: (health_ratio(u), -threats(u["position"]), u["id"])):
        wounded = health_ratio(ally) <= HALF_HEALTH
        urgent = wounded or threats(ally["position"]) > 1
        if not raon and not urgent and can_attack:
            continue
        protect = available(PROTECT, ally)
        if healthy and not actor.get("protectedById") and not ally.get("protectingId"):
            swap = available(SWAP, ally)
            if raon:
                contact = raon_contact(actor, ally, forecasts, "damageRandom" in battle, swap, protect)
            else:
                contact = swap if swap and wounded and not threats(actor["position"]) else protect
            if contact:
                return contact
            if urgent and not protect and PROTECT in actions:
                cost = actor["battleSkillActions"][actions[PROTECT]]["apCost"]
                step = approach_ally(battle, actor, ally, cost, threats)
                if step:
                    return step
        if (raon and protect) or urgent or not healthy or not can_attack:
            rally = available(RALLY, ally)
            if rally:
                return rally
    return None


def interception(battle, actor, allies, enemies):
    """아군 가까이 온 적을 우선 저지하고, 선제 이동 시 대형을 벗어나지 않는다."""
    if actor["ap"] < ATTACK_COST:
        return GUARD if actor["ap"] >= GUARD_COST else END_TURN
    near, far = actor["range"]
    if any(near <= gap(actor["position"], enemy["position"]) <= far for enemy in enemies):
        return ATTACK
    if not allies:
        return None
    choices = []
    for enemy in enemies:
        separation = min(gap(unit["position"], enemy["position"]) for unit in allies)
        early = separation > FORMATION_DISTANCE
        if early and separation > FORMATION_DISTANCE + enemy.get("move", enemy.get("maxAp", 0)):
            continue
        plan = approach(battle, actor, [enemy], [actor["range"]])
        if not plan or not plan[2]:
            continue
        cost, key, step, _ = plan
        if early:
            if gap(step, enemy["position"]) >= gap(actor["position"], enemy["position"]):
                continue
            if all(gap(step, unit["position"]) > FORMATION_DISTANCE for unit in allies):
                continue
        choices.append((early, cost, key, step))
    return EscortStep(min(choices)[-1]) if choices else GUARD


def finished_escort(battle, actor, raon):
    """마지막 확정 행동을 사용해 자동 전투 재조회에서도 같은 턴에 다시 교대하지 않는다."""
    if actor.get("protectingId"):
        return True
    log = battle.get("spectatorActions")
    if not log:
        return False
    last = log[-1]
    if last.get("turnId") != battle["turnId"] or last.get("actorIndex") != battle["units"].index(actor):
        return False
    action = actor["battleSkillActions"].get(last.get("actionId"), {})
    return action.get("skillId") == companions.ESCORT or (raon and last.get("action") == ATTACK)


def legacy_defender(battle, actor, allies, enemies):
    """호위 액션 없이 저장된 방어형은 기존처럼 주인공 근처로 복귀한다."""
    if not allies or not enemies:
        return None
    hero = battle["units"][0]
    target = min(enemies, key=lambda unit: gap(actor["position"], unit["position"]))
    if gap(actor["position"], target["position"]) <= 1 or gap(hero["position"], target["position"]) <= 2:
        return None
    if actor["ap"] > 0 and gap(hero["position"], actor["position"]) > 1:
        plan = approach(battle, actor, [hero], [(1, 1)])
        if plan and plan[2]:
            return EscortStep(plan[2])
    return GUARD if actor["ap"] >= GUARD_COST else END_TURN


def continue_support_turn(actor, last):
    """기본 대여 동료도 접근 후 호위를 재평가하고 호위 직후에는 방어 기회를 얻는다."""
    if last["action"] == GUARD:
        return False
    if actor.get("automaticPattern") or actor.get("storyCompanion"):
        return True
    skills = actor.get("battleSkillActions", {})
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
    actions = {a["effect"]: key for key, a in actor.get("battleSkillActions", {}).items()
               if a["skillId"] == companions.ESCORT}
    if not raon and not actions:
        return None
    living = [u for u in battle["units"] if u["hp"] and u["id"] != actor["id"]]
    allies = [u for u in living if u["side"] == actor["side"]]
    enemies = [u for u in living if u["side"] != actor["side"]]
    if not actions:
        return legacy_defender(battle, actor, allies, enemies)
    if finished_escort(battle, actor, raon):
        return GUARD if actor["ap"] >= GUARD_COST else END_TURN
    if not raon:
        healing = healing_choice(battle, actor, allies)
        if healing:
            return healing
    choice = escort_choice(battle, actor, allies, enemies, actions, raon)
    if choice or not raon:
        return choice
    return interception(battle, actor, allies, enemies)
