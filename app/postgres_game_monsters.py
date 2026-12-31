"""공개 몬스터 원장을 전투 시작에 고정하고 난수 소모 없이 다음 행동을 선택한다."""
from app.domain import battle_stance, swordplay as sword, battle_priorities, spore_snail
from app.domain.action_points import AP, AP_COST, basic_attack_cost, can_accumulate_ap
from app.domain.game_states import ACTION_ATTACK, ACTION_END_TURN, ACTION_MOVE
from app.combat_stats import PHYSICAL_ACTIVITY, SLOTS
from app.battle_damage import DAMAGE_RANDOM
from app.domain.battle_stats import HP, BASIC_ATTACK_AVAILABLE, DRAIN, EQUIPMENT, MAIN_HAND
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
    DAMAGE_EFFECTS, EFFECT, FEEDING_ANATOMY, SKILL_ACTIONS, automatic_healing, can_use_skill,
    capture_tactics, hit_target, skill_damage, legal_sword_target, multi_attack_value, wind_path, wind_strike,
)
from slime_engine.geometry import grid_distance, within_range
from slime_engine.targeting import ATTACK_RANGE, AttackOption, preferred_attack, skill_range
from app.domain.battle_footprint import POSITION, UNITS
from slime_engine.spawn import SIDE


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
    unit.update(combatSkillPolicy=1, learnedSkills=skills, equipment=dict(slots={}),
                basicAttackAvailable=physical > 0)
    # 원본은 변형 무기의 보너스를 더하기 전에 AP를 계산한다.
    capture_tactics(unit, dict(attributes=attrs, skills=skills, battleSkillLoadout=list(skills),
                               feedingAnatomy=profile[FEEDING_ANATOMY]))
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
        options.append(AttackOption(damage, attack_cost, PHYSICAL_ACTIVITY, ACTION_ATTACK))

    for key, skill in attacks.items():
        if not within_range(steps, *skill_range(skill)) or not legal_sword_target(battle, actor, key, target):
            continue
        preview = wind_strike(skill, wind_path(battle, actor, target)[1]) if key == sword.WIND_PATH else skill
        damage = skill_damage(actor, preview, recipient, factor, intended=target)
        cost = skill[AP_COST]
        # 피해와 비용이 같은 기본 공격이 있으면 흡수 효과가 있는 스킬만 별도로 비교한다.
        if options:
            first = options[0]
            if (first.action_id == PHYSICAL_ACTIVITY and first.damage == damage
                    and first.ap_cost == cost and not skill[DRAIN]):
                continue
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


def decide(battle: dict, actor: dict, targets: list[dict]) -> tuple:
    """회복을 우선하고 이동 또는 공격 한 건을 고른다. 선택만으로 AP나 난수 순번은 바뀌지 않는다."""
    healing_skills, attacks = {}, {}
    attack_ranges = []
    # 방출 뒤에는 배운 스킬을 보존하되 접근 거리와 공격 선택 모두 기본 공격만 기준으로 삼는다.
    available_skills = {} if actor.get(spore_snail.PHASE) == spore_snail.SPENT else actor[SKILL_ACTIONS]
    for key, skill in available_skills.items():
        if not can_use_skill(actor, key, skill, actor[AP]):
            continue
        if skill[EFFECT] == HEALING:
            healing_skills[key] = skill
        elif skill[EFFECT] in DAMAGE_EFFECTS:
            if key in (sword.DISENGAGE, sword.DOUBLE, sword.THRUST, sword.WIND_PATH) and not any(
                legal_sword_target(battle, actor, key, target) for target in targets
            ):
                continue
            attacks[key] = skill
            attack_ranges.append((skill_range(skill), skill[AP_COST]))

    if healing_skills:
        allies = [unit for unit in battle[UNITS] if unit[SIDE] == actor[SIDE]]
        healing = automatic_healing(battle, actor, allies, healing_skills)
        if healing:
            return healing, None

    if actor[BASIC_ATTACK_AVAILABLE]:
        cost = basic_attack_cost(battle)
        # 지금 쓸 수 있는 스킬이 없을 때만 이후 턴의 기본 공격을 위해 접근한다.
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
    return selected.action, target
