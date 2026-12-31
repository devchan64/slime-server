"""사용자 패턴이 없는 검사의 한 행동을 고른다. 미리보기와 같은 조건을 쓰고 난수를 소비하지 않는다."""
from fractions import Fraction

from slime_engine.geometry import grid_distance
from slime_engine.battle_actions import clear_line
from slime_engine.battlefield import permits_battle_step
from slime_engine.spawn import SIDE
from slime_engine.targeting import ATTACK_RANGE

from app.battle_damage import DAMAGE_RANDOM
from app.domain import swordplay as sword
from app.domain.action_points import AP, AP_COST, MAX_AP, next_turn_ap, basic_attack_cost
from app.domain.battle_footprint import ID, POSITION, UNITS
from app.domain.battle_stats import HP
from app.escort_ai import attack_options
from app.postgres_game_movement import BATTLEFIELD, occupied
from app.postgres_game_tactics import (
    ALWAYS, SKILL_ACTIONS, direct_melee_attack, attack_value, hit_target, multi_attack_value, skill_choice, skill_damage, wind_path, wind_strike,
)

DIRECT = (sword.CUT, sword.WIND_PATH, sword.THRUST, sword.DISENGAGE, sword.DOUBLE)
WATCH_DISTANCES = (3, 4)


def incoming_melee(battle: dict, actor: dict, enemy: dict) -> bool:
    """직선 접근이 가능할 때만 길목을 지킨다. 헛기다린 다음 턴에는 접근한다."""
    origin, dest = actor[POSITION], enemy[POSITION]
    steps = grid_distance(origin, dest)
    if (actor.get(sword.WATCH_MISSED) or steps not in WATCH_DISTANCES
            or enemy.get(ATTACK_RANGE, (0, 0))[1] != 1):
        return False
    return clear_line(origin, dest, steps, occupied=occupied(battle, actor),
                      permits_step=lambda start, end: permits_battle_step(battle[BATTLEFIELD], start, end))


def defensive_choice(battle: dict, actor: dict, attack_cost: int) -> tuple | None:
    """방어 비용 때문에 다음 턴에도 공격 AP를 모으지 못한다면 이월한다."""
    guard = skill_choice(battle, actor, dict(actionId=sword.preferred_guard(actor)))
    if not guard or MAX_AP not in actor:
        return guard
    after = {**actor, AP: actor[AP] - guard[1][AP_COST]}
    if next_turn_ap(after, battle) <= actor[AP] and next_turn_ap(actor, battle) > actor[AP]:
        if actor[AP] <= attack_cost:
            return None
    return guard


def lacks_attack_budget(battle: dict, enemy: dict) -> bool:
    """단독 적의 회복 후 공격 후보를 확인한다. 구 사본과 이동 후 공격 가능성은 보수적으로 남긴다."""
    if AP not in enemy or MAX_AP not in enemy or SKILL_ACTIONS not in enemy:
        return False
    return not any(attack_options(enemy, battle=battle))


def can_trigger_return_wind(battle, enemy):
    for _, _, action in attack_options(enemy, battle=battle):
        key = next((key for key, skill in enemy.get(SKILL_ACTIONS, {}).items() if skill is action), None)
        if direct_melee_attack(enemy, action, key):
            return True
    return False


def sword_choice(battle: dict, actor: dict) -> tuple | None:
    """위협이 여러 방향이면 방어 비용을 남긴다. 남은 AP가 적을 때만 단일 검사에게 반격한다."""
    skills = actor[SKILL_ACTIONS]
    enemies = [unit for unit in battle[UNITS] if unit[HP] and unit[SIDE] != actor[SIDE]]
    if not enemies:
        return None
    enemies.sort(key=lambda unit: grid_distance(actor[POSITION], unit[POSITION]))
    close = [unit for unit in enemies if grid_distance(actor[POSITION], unit[POSITION]) == 1]
    if sword.armed(actor) and sword.CUT not in skills:
        for key in (sword.WIND_PATH, sword.RETURN_WIND):
            if key in skills:
                choice = skill_choice(battle, actor, dict(actionId=key, condition=ALWAYS))
                if choice and (key != sword.RETURN_WIND or can_trigger_return_wind(battle, choice[2])):
                    return choice
    if not sword.armed(actor) or sword.CUT not in skills:
        return defensive_choice(battle, actor, basic_attack_cost(battle)) if close else None

    budget = actor[AP]
    cut_cost = skills[sword.CUT][AP_COST]
    guard = defensive_choice(battle, actor, cut_cost)
    reserve = guard[1][AP_COST] if guard and len(close) > 1 else 0
    pair = skill_choice(battle, actor, dict(actionId=sword.DOUBLE))
    options = []
    for target in enemies:
        recipient, factor = hit_target(battle, target)
        for key in DIRECT:
            choice = skill_choice(battle, actor, dict(actionId=key, targetId=target[ID], condition=ALWAYS))
            if not choice:
                continue
            skill = choice[1]
            cost = skill[AP_COST]
            extra_value = 0
            if key == sword.WIND_PATH:
                _, victims = wind_path(battle, actor, target)
                skill = wind_strike(skill, victims)
                for other in victims:
                    if other is not target:
                        actual, multiplier = hit_target(battle, other)
                        damage = skill_damage(actor, skill, actual, multiplier, intended=other)
                        extra_value += attack_value(battle, actual, damage)
            maximum = skill_damage(actor, skill, recipient, factor, intended=target)
            minimum = 1 if DAMAGE_RANDOM in battle else maximum
            if (budget < cost + reserve <= actor[MAX_AP] and minimum < recipient[HP]):
                continue
            if pair:
                score = multi_attack_value(battle, actor, target, key, maximum, cost)
            else:
                score = (attack_value(battle, recipient, maximum) + extra_value) / cost
            options.append((score, -cost, -recipient[HP], choice))

    if len(enemies) == 1 and close and budget < 2 * cut_cost:
        reaction = sword.RETURN_WIND if sword.RETURN_WIND in skills else sword.PARRY
        parry = skill_choice(battle, actor, dict(actionId=reaction, targetId=close[0][ID]))
        if parry and (reaction == sword.PARRY or can_trigger_return_wind(battle, close[0])):
            recipient, factor = hit_target(battle, close[0])
            cut = skill_damage(actor, skills[sword.CUT], recipient, factor, intended=close[0])
            # 남은 체력이 베기 기대 피해 이하라면 바로 마무리한다.
            expected = Fraction(cut + 1, 2) if DAMAGE_RANDOM in battle else cut
            if recipient[HP] > expected:
                if lacks_attack_budget(battle, close[0]):
                    for _, _, _, choice in options:
                        if choice[0] == sword.CUT:
                            return choice
                return parry
    if options:
        return max(options, key=lambda option: option[:3])[3]
    if close:
        return guard
    if incoming_melee(battle, actor, enemies[0]):
        return skill_choice(battle, actor, dict(actionId=sword.POINT))
    return None
