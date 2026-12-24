"""공개 몬스터 원장을 전투 시작에 고정하고 난수 소모 없이 다음 행동을 선택한다."""
from app.postgres_game_movement import approach
from functools import lru_cache

import yaml

from app.content_release import collect
from app.postgres_game_inventory import catalog
from app.postgres_game_tactics import capture_tactics, exact_hp, hit_target, skill_choice, skill_damage
from app.postgres_game_world import distance, point
from slime_core.combat import resolve_hit_damage


@lru_cache(maxsize=1)
def profiles():
    files = collect()

    def read(name):
        return yaml.safe_load(files["ledger/monsters/" + name])["data"]

    base = read("skills.yaml")
    variants = read("skill-variants.yaml")
    definitions = read("index.yaml")["includes"]["monsters"]
    if base["version"] != 1 or variants["version"] != 1 or set(base["profiles"]) != set(definitions):
        raise ValueError("몬스터 스킬 원장 버전과 종별 등록 범위를 확인하세요.")
    rules = catalog()
    for entry in [*base["profiles"].values(), *variants["variants"].values()]:
        skills = entry["skills"]
        attrs = entry.get("attributes", entry)
        weapon = entry.get("weaponDefinitionId")
        if not skills or any(k not in rules["skillIndex"]["includes"]["skills"]
                             or type(v) is not int or v < 0 for k, v in skills.items()):
            raise ValueError("몬스터 보유 스킬과 레벨을 확인하세요.")
        if attrs["spirit"] < 1 or (any(skills.get(k) for k in ("fire_magic","ice_magic","healing_magic"))
                                   and min(attrs["spirit"], attrs.get("intellect", 2)) < 2):
            raise ValueError("몬스터 주문 능력치를 확인하세요.")
        if bool(weapon) != bool(skills.get("longsword_technique")) or (weapon and
                (entry.get("baseSpecies") != "giant" or rules["craft"][weapon]["category"] != "longsword")):
            raise ValueError("몬스터 무기와 검술 조합을 확인하세요.")
    return base["profiles"], variants["variants"], {k: read(v) for k,v in definitions.items()}


def validate_encounters(encounters):
    base, variants, _ = profiles()
    for encounter in encounters.values():
        species = encounter["speciesId"]
        variant = encounter.get("skillVariantId")
        if species not in base or (variant is not None and variants.get(variant, {}).get("baseSpecies") != species):
            raise ValueError("조우의 종과 스킬 변형을 확인하세요.")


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
        return max(1, (10 + 2 * body) * (100 + 5 * level) * stats["attackPercent"] // 10000)

    unit.update(monsterVariantId=variant, name=profile["name"], hp=5+body*5, maxHp=5+body*5,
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
    ranges = [actor["range"]] if actor["basicAttackAvailable"] else []
    for key, skill in actor["battleSkillActions"].items():
        if skill["apCost"] > actor["ap"]:
            continue
        weapon = actor["equipment"]["slots"].get("main_hand")
        if skill["requiredEquipment"] and (not weapon or not weapon["currentDurability"]):
            continue
        if skill["effect"] == "healing":
            for unit in battle["units"]:
                if unit["side"] != actor["side"] or exact_hp(unit)*2 > unit["maxHp"]*100:
                    continue
                choice = skill_choice(battle,actor,dict(actionId=key,condition="ALWAYS",targetId=unit["id"]))
                if choice:
                    amount = min(unit["maxHp"]*100-exact_hp(unit), actor["spiritHundredths"]*skill["powerBasisPoints"]//10000)
                    healing.append((-amount,skill["apCost"],unit["id"],key,choice))
        elif skill["effect"] in ("physical_damage","magic_damage","physical_drain"):
            attacks[key] = skill
            ranges.append((skill["minimumRange"],skill["maximumRange"]))
    if healing:
        return min(healing)[-1], None
    plan = approach(battle,actor,targets,ranges) if ranges and actor["ap"] > 0 else None
    if not plan:
        return "END_TURN", None
    _,_,first,target = plan
    if first:
        return "MOVE", first
    recipient, factor = hit_target(battle,target)
    steps = distance(point(actor["position"]),point(target["position"]))
    options = []
    if actor["basicAttackAvailable"] and actor["ap"] >= 3 and actor["range"][0] <= steps <= actor["range"][1]:
        damage = resolve_hit_damage(actor["attack"],recipient["defense"]*factor,recipient.get("guard",False),
                                    minimum_damage=1,guard_divisor=2)
        options.append((damage,3,"physical_activity","ATTACK"))
    for key,skill in attacks.items():
        if skill["minimumRange"] <= steps <= skill["maximumRange"]:
            damage = skill_damage(actor,skill,recipient,factor)
            if options and options[0][:3] == (damage,skill["apCost"],"physical_activity") and not skill["drainBasisPoints"]:
                continue
            options.append((damage,skill["apCost"],key,(key,skill,target)))
    if not options:
        return "END_TURN", None
    fits = [v for v in options if v[0]*100 <= exact_hp(recipient)]
    selected = min(fits,key=lambda v:(-v[0],v[1],v[2])) if fits else min(options,key=lambda v:v[1:3])
    return selected[-1],target
