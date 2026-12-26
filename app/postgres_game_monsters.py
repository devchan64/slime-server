"""공개 몬스터 원장을 전투 시작에 고정하고 난수 소모 없이 다음 행동을 선택한다."""
from slime_engine.health import HP_SCALE
from app.domain.action_points import AP, ATTACK_COST
from app.domain.game_states import ACTION_ATTACK
from app.combat_stats import PHYSICAL_ACTIVITY
from app.domain.battle_stats import ATTACK_VALUE, DEFENSE_VALUE, GUARDING, hit_damage
from app.domain.battle_stats import ATTACK_PERCENT, HEALING, MAX_HP, effective_healing, exact_hp, monster_attack
from app.monster_profiles import (
    profiles as profiles,
    validate_encounters as validate_encounters,
)
from app.domain.vitality import starting_health
from app.postgres_game_movement import approach


from app.postgres_game_inventory import catalog
from app.postgres_game_tactics import DAMAGE_EFFECTS, EFFECT, SKILL_ACTIONS, capture_tactics, hit_target, skill_choice, skill_damage
from slime_engine.geometry import grid_distance, within_range
from slime_engine.targeting import ATTACK_RANGE, skill_range
from app.domain.battle_footprint import POSITION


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
    physical = skills.get("physical_activity", 0)
    unit.update(combatSkillPolicy=1, learnedSkills=skills, equipment=dict(slots={}),
                basicAttackAvailable=physical > 0, feedingAnatomy=profile["feedingAnatomy"])
    # 원본은 변형 무기의 보너스를 더하기 전에 AP를 계산한다.
    capture_tactics(unit, dict(attributes=attrs, skills=skills, battleSkillLoadout=list(skills),
                               feedingAnatomy=profile["feedingAnatomy"]))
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
        unit["equipment"]["slots"]["main_hand"] = dict(definitionId=weapon, category=spec["category"],
            currentDurability=spec["maxDurability"], maxDurability=spec["maxDurability"])
        unit.update(unarmedAttack=attack(physical), basicAttackAvailable=False,
                    attack=attack(max(physical,skills["longsword_technique"]))+spec["statBonus"]["attackFlat"])


def decide(battle, actor, targets):
    healing, attacks = [], {}
    ranges = [actor[ATTACK_RANGE]] if actor["basicAttackAvailable"] else []
    for key, skill in actor[SKILL_ACTIONS].items():
        if skill["apCost"] > actor["ap"]:
            continue
        weapon = actor["equipment"]["slots"].get("main_hand")
        if skill["requiredEquipment"] and (not weapon or not weapon["currentDurability"]):
            continue
        if skill[EFFECT] == HEALING:
            for unit in battle["units"]:
                if unit["side"] != actor["side"] or exact_hp(unit) * 2 > unit[MAX_HP] * HP_SCALE:
                    continue
                choice = skill_choice(battle,actor,dict(actionId=key,condition="ALWAYS",targetId=unit["id"]))
                if choice:
                    amount = effective_healing(actor, skill, unit)
                    healing.append((-amount,skill["apCost"],unit["id"],key,choice))
        elif skill[EFFECT] in DAMAGE_EFFECTS:
            attacks[key] = skill
            ranges.append(skill_range(skill))
    if healing:
        return min(healing)[-1], None
    plan = approach(battle,actor,targets,ranges) if ranges and actor["ap"] > 0 else None
    if not plan:
        return "END_TURN", None
    _,_,first,target = plan
    if first:
        return "MOVE", first
    recipient, factor = hit_target(battle,target)
    steps = grid_distance(actor[POSITION], target[POSITION])
    options = []
    if actor["basicAttackAvailable"] and actor[AP] >= ATTACK_COST and within_range(steps, *actor[ATTACK_RANGE]):
        damage = hit_damage(actor[ATTACK_VALUE], recipient[DEFENSE_VALUE], recipient.get(GUARDING, False),
                            defense_multiplier=factor)
        options.append((damage, ATTACK_COST, PHYSICAL_ACTIVITY, ACTION_ATTACK))
    for key,skill in attacks.items():
        if within_range(steps, *skill_range(skill)):
            damage = skill_damage(actor, skill, recipient, factor, intended=target)
            if options and options[0][:3] == (damage,skill["apCost"], PHYSICAL_ACTIVITY) and not skill["drainBasisPoints"]:
                continue
            options.append((damage,skill["apCost"],key,(key,skill,target)))
    if not options:
        return "END_TURN", None
    fits = [v for v in options if v[0] * HP_SCALE <= exact_hp(recipient)]
    selected = min(fits,key=lambda v:(-v[0],v[1],v[2])) if fits else min(options,key=lambda v:v[1:3])
    return selected[-1],target
