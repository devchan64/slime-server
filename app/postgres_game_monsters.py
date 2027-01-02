"""공개 몬스터 원장을 전투 시작에 고정하고 난수 소모 없이 다음 행동을 선택한다."""
from fractions import Fraction

from app.domain import support_magic
from app.domain import common_actions as common
from app.domain import battle_stance, swordplay as sword, battle_priorities, spore_snail
from app.domain.skill_loadout import LEARNED_ACTIONS
from app.longsword_identifiers import BATTLE_ACTION_LOADOUT
from app.domain.action_points import AP, AP_COST, basic_attack_cost, can_accumulate_ap
from app.domain.game_states import ACTION_ATTACK, ACTION_END_TURN, ACTION_MOVE
from app.combat_stats import PHYSICAL_ACTIVITY, SLOTS
from app.battle_damage import DAMAGE_RANDOM
from app.domain.battle_stats import health_ratio, HP, BASIC_ATTACK_AVAILABLE, DRAIN, EQUIPMENT, MAIN_HAND
from app.domain.battle_stats import ATTACK_VALUE, DEFENSE_VALUE, hit_damage
from app.domain.battle_stats import ATTACK_PERCENT, HEALING, exact_hp, monster_attack
from app.monster_profiles import (
    profiles as profiles,
    validate_encounters as validate_encounters,
)
from app.domain.vitality import starting_health
from app.postgres_game_movement import attack_approach
from app.postgres_game_inventory import catalog
from app.postgres_game_tactics import (
    ALWAYS, DAMAGE_EFFECTS, EFFECT, FEEDING_ANATOMY, SKILL_ACTIONS, automatic_healing, can_use_skill,
    HALF_HEALTH, direct_melee_attack, capture_tactics, skill_choice, hit_target, skill_damage, legal_sword_target, multi_attack_value, wind_path, wind_strike,
)
from slime_engine.geometry import grid_distance, within_range
from slime_engine.targeting import ATTACK_RANGE, AttackOption, preferred_attack, skill_range
from app.domain.battle_footprint import ID, POSITION, UNITS
from slime_engine.spawn import SIDE
from slime_engine.health import HP_SCALE
from app.swordplay_ai import can_trigger_return_wind

ACTION_POLICY = "monsterActionPolicy"
SLOT_POLICY = 1
EARLY_CARE = Fraction(3, 4)


def equip_monster(unit, species, variant=None):
    base, variants, definitions = profiles()
    if species not in base and variant is None:
        return  # 기존 외부 샘플 종은 단일 행동을 유지한다.
    stats = definitions[species]
    profile = variants[variant] if variant else base[species]
    if variant and profile["baseSpecies"] != species:
        raise ValueError("잘못된 몬스터 변형입니다.")
    skills = profile["skills"].copy()
    attrs = profile["attributes"] if variant else dict(body=stats["body"], spirit=profile["spirit"])
    physical = skills.get(PHYSICAL_ACTIVITY, 0)
    # 구 전투의 행동 순서를 유지하기 위해 새 사본을 만들 때만 정책을 기록한다.
    unit[ACTION_POLICY] = SLOT_POLICY
    unit.update(combatSkillPolicy=1, learnedSkills=skills, equipment=dict(slots={}),
                basicAttackAvailable=physical > 0)
    # 원본은 변형 무기의 보너스를 더하기 전에 AP를 계산한다.
    tactics = dict(attributes=attrs, skills=skills, battleActionLoadout=list(profile[BATTLE_ACTION_LOADOUT]),
                   feedingAnatomy=profile[FEEDING_ANATOMY])
    if LEARNED_ACTIONS in profile:
        tactics[LEARNED_ACTIONS] = profile[LEARNED_ACTIONS]
    capture_tactics(unit, tactics)
    if not variant:
        return
    body = attrs["body"]

    def attack(level):
        return monster_attack(body, level, stats[ATTACK_PERCENT])

    unit.update(monsterVariantId=variant, name=profile["name"], hp=starting_health(body), maxHp=starting_health(body),
                defense=body, attack=attack(physical))
    weapon = profile["weaponDefinitionId"]
    if weapon:
        spec = catalog()["craft"][weapon]
        unit[EQUIPMENT][SLOTS][MAIN_HAND] = dict(definitionId=weapon, category=spec["category"],
            currentDurability=spec["maxDurability"], maxDurability=spec["maxDurability"])
        unit[sword.SWORD_ATTACK] = attack(physical) + spec["statBonus"]["attackFlat"]
        unit.update(unarmedAttack=attack(physical), basicAttackAvailable=False,
                    attack=attack(max(physical,skills["longsword_technique"]))+spec["statBonus"]["attackFlat"])


def attack_choice(battle: dict, actor: dict, target: dict, attacks: dict[str, dict]) -> AttackOption | None:
    """사거리는 원래 대상 기준이다. 호위 시 방어력과 남은 체력은 피격자 기준으로 비교한다."""
    recipient, factor = hit_target(battle, target)
    steps = grid_distance(actor[POSITION], target[POSITION])
    options = []
    attack_cost = basic_attack_cost(battle)
    if actor[BASIC_ATTACK_AVAILABLE] and actor[AP] >= attack_cost and within_range(steps, *actor[ATTACK_RANGE]):
        damage = hit_damage(actor[ATTACK_VALUE], recipient[DEFENSE_VALUE], sword.guard_value(recipient),
                            defense_multiplier=factor)
        damage = battle_stance.basic_damage(actor, recipient, damage)
        if direct_melee_attack(actor) and recipient is target:
            damage = common.melee_limit(recipient, damage, sword.guard_value(recipient))
        options.append(AttackOption(damage, attack_cost, PHYSICAL_ACTIVITY, ACTION_ATTACK))

    for key, skill in attacks.items():
        if not within_range(steps, *skill_range(skill)) or not legal_sword_target(battle, actor, key, target):
            continue
        preview = wind_strike(skill, wind_path(battle, actor, target)[1]) if key == sword.WIND_PATH else skill
        damage = skill_damage(actor, preview, recipient, factor, intended=target)
        if direct_melee_attack(actor, skill, key):
            damage = common.melee_limit(recipient, damage, sword.guard_value(recipient))
        cost = skill[AP_COST]
        # 구 전투는 기본 공격 동률 우선을 보존한다. 새 사본은 같은 비용과 피해의 편성 동작을 보여 준다.
        if options and options[0].action_id == PHYSICAL_ACTIVITY:
            basic = options[0]
            if basic.damage == damage and basic.ap_cost == cost and not skill[DRAIN]:
                if actor.get(ACTION_POLICY) != SLOT_POLICY:
                    continue
                options.pop(0)
        options.append(AttackOption(damage, cost, key, (key, skill, target)))

    guard = sword.preferred_guard(actor)
    skills = actor.get(SKILL_ACTIONS, {})
    if guard and steps == 1 and sword.DOUBLE in skills and sword.second_targets(battle, actor, target):
        # 직각으로 포위된 검사는 단일 공격으로 확실히 처치할 수 없으면 방어 비용을 남긴다.
        options = [option for option in options if option.ap_cost + skills[guard][AP_COST] <= actor[AP]
                   or (1 if DAMAGE_RANDOM in battle else option.damage) >= recipient[HP]
                   or option.action_id == sword.DOUBLE]
    if not options:
        return None
    if any(option.action_id == sword.DOUBLE for option in options):
        def value(option):
            score = multi_attack_value(battle, actor, target, option.action_id, option.damage, option.ap_cost)
            return score, -option.ap_cost

        return max(options, key=value)
    return preferred_attack(options, exact_hp(recipient), order=battle_priorities.monster_attack)


def support_choice(battle: dict, actor: dict, enemies: list[dict], attacks: dict):
    """처치 가능한 공격을 우선한다. 탐색 중에는 사용 횟수와 AP를 바꾸지 않는다."""
    spells = [(key, skill[EFFECT]) for key, skill in actor[SKILL_ACTIONS].items()
              if skill[EFFECT] in support_magic.EFFECTS and key not in actor.get(support_magic.USED, ())]
    if not spells:
        return None
    nearest = sorted(enemies, key=lambda unit: grid_distance(actor[POSITION], unit[POSITION]))
    for enemy in nearest:
        option = attack_choice(battle, actor, enemy, attacks)
        if option and support_magic.reduced_damage(actor, enemy, option.damage) >= enemy[HP]:
            return option.action, enemy
    for key, effect in spells:
        candidates = nearest
        if effect == support_magic.BARRIER:
            # 뒤에 행동할 동료는 플레이어의 차례가 오기 전에 보호막이 만료된다.
            eligible = battle[UNITS][:battle[UNITS].index(actor) + 1]
            candidates = [unit for unit in eligible if unit[SIDE] == actor[SIDE] and unit[HP]
                          and any(grid_distance(unit[POSITION], enemy[POSITION]) == 1 for enemy in nearest)]
            candidates.sort(key=lambda unit: (unit is actor, health_ratio(unit)))
        for target in candidates:
            choice = skill_choice(battle, actor, dict(actionId=key, targetId=target[ID], condition=ALWAYS))
            if choice:
                return choice, target
    return None


def counter_choice(battle: dict, actor: dict, targets: list[dict], selected: AttackOption) -> tuple | None:
    """마지막 공격 한 번의 예산만 남고 즉시 처치하기 어려울 때 단독 근접 상대에게 반격을 예약한다."""
    if len(targets) != 1 or actor[AP] >= 2 * selected.ap_cost:
        return None
    enemy = targets[0]
    if grid_distance(actor[POSITION], enemy[POSITION]) != 1:
        return None
    expected = Fraction(selected.damage + 1, 2) if DAMAGE_RANDOM in battle else selected.damage
    if exact_hp(enemy) <= expected * HP_SCALE or not can_trigger_return_wind(battle, enemy):
        return None
    return skill_choice(battle, actor, dict(actionId=sword.RETURN_WIND, targetId=enemy[ID]))


def early_care(battle: dict, actor: dict, allies: list[dict], skills: dict[str, dict]) -> tuple | None:
    """긴급 회복을 선택하지 못하면 기본 공격 여유를 남긴 채 가장 저렴한 회복으로 중간 부상을 돌본다."""
    cheapest = min(skills, key=lambda key: (skills[key][AP_COST], key))
    if actor[AP] < skills[cheapest][AP_COST] + basic_attack_cost(battle):
        return None
    for unit in sorted(allies, key=lambda ally: (health_ratio(ally), ally[ID])):
        if HALF_HEALTH < health_ratio(unit) <= EARLY_CARE:
            choice = skill_choice(battle, actor, dict(actionId=cheapest, targetId=unit[ID], condition=ALWAYS))
            if choice:
                return choice
    return None


def decide(battle: dict, actor: dict, targets: list[dict]) -> tuple:
    """위기 대응과 돌진을 검토한 뒤 회복·접근·공격을 비교한다. 선택은 AP나 난수를 소비하지 않는다."""
    healing_skills, attacks = {}, {}
    attack_ranges = []
    # 방출 뒤에는 배운 지식을 보존하되 접근 거리와 공격 선택 모두 기본 공격만 기준으로 삼는다.
    available_skills = {} if actor.get(spore_snail.PHASE) == spore_snail.SPENT else actor[SKILL_ACTIONS]
    if any(key in available_skills for key in common.SELF_ACTIONS) and health_ratio(actor) <= HALF_HEALTH:
        if any(grid_distance(actor[POSITION], enemy[POSITION]) == 1 for enemy in targets):
            for key in common.SELF_ACTIONS:
                choice = skill_choice(battle, actor, dict(actionId=key))
                if choice:
                    return choice, actor
    for key, skill in available_skills.items():
        if not can_use_skill(actor, key, skill, actor[AP]):
            continue
        if skill[EFFECT] == HEALING:
            healing_skills[key] = skill
        elif skill[EFFECT] in DAMAGE_EFFECTS:
            if key == common.CHARGE:
                # 돌진은 지금 직선 경로가 열렸을 때만 사용한다. 막힌 돌진 사거리로 접근을 멈추지 않는다.
                for enemy in targets:
                    if legal_sword_target(battle, actor, key, enemy):
                        return (key, skill, enemy), enemy
                continue
            if key in (sword.DISENGAGE, sword.DOUBLE, sword.THRUST, sword.WIND_PATH) and not any(
                legal_sword_target(battle, actor, key, target) for target in targets
            ):
                continue
            attacks[key] = skill
            attack_ranges.append((skill_range(skill), skill[AP_COST]))

    if healing_skills:
        allies = [unit for unit in battle[UNITS] if unit[SIDE] == actor[SIDE]]
        healing = automatic_healing(battle, actor, allies, healing_skills)
        if not healing and actor.get(ACTION_POLICY) == SLOT_POLICY:
            healing = early_care(battle, actor, allies, healing_skills)
        if healing:
            return healing, None

    support = support_choice(battle, actor, targets, attacks) if available_skills else None
    if support:
        return support

    if actor[BASIC_ATTACK_AVAILABLE]:
        cost = basic_attack_cost(battle)
        # 지금 쓸 수 있는 지식이 없을 때만 이후 턴의 기본 공격을 위해 접근한다.
        if actor[AP] >= cost or (not attack_ranges and can_accumulate_ap(actor, battle, cost)):
            attack_ranges.append((actor[ATTACK_RANGE], cost))

    plan = attack_approach(battle, actor, targets, attack_ranges) if attack_ranges and actor[AP] > 0 else None
    if not plan:
        return ACTION_END_TURN, None
    _, _, first, target = plan
    if first:
        return ACTION_MOVE, first

    selected = attack_choice(battle, actor, target, attacks)
    if selected is None:
        return ACTION_END_TURN, None
    if actor.get(ACTION_POLICY) == SLOT_POLICY and sword.RETURN_WIND in available_skills:
        counter = counter_choice(battle, actor, targets, selected)
        if counter:
            return counter, target
    return selected.action, target
