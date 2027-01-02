"""월드 적재와 전투 시작에 동일한 종·변형 정의를 적용한다."""

from functools import lru_cache

import yaml

from app.domain.battle_skills import ACTIONS
from app.domain.player_precision import ATTRIBUTES, PLAYER_ATTRIBUTE_FIELD_NAMES, SPIRIT_ATTRIBUTE
from app.domain.skill_growth import growth_shortfalls, INCLUDES, SKILLS
from app.domain.skill_loadout import FEEDING_ANATOMY, ActionLoadout, learned_actions, unlocked_actions, SKILL_INDEX, LOADOUT_LIMIT
from app.longsword_identifiers import BATTLE_ACTION_LOADOUT

from app.content_release import collect
from app.learning_policy import KNOWLEDGE_PATH, compile_policy
from app.monster_knowledge import OVERLAYS, RESERVE_PROFILES, RISK_INPUT, apply_profiles, validate_reserve_profiles
from app.domain.knowledge import KNOWLEDGE
from app.domain.player import DATA
from app.postgres_game_inventory import catalog


PROFILE_VERSION = 2
GIANT_SPECIES = "giant"
LONGSWORD_CATEGORY = "longsword"


@lru_cache(maxsize=1)
def profiles():
    return load_profiles(collect(), catalog())


def load_profiles(files, rules):

    def read(name):
        return yaml.safe_load(files["ledger/monsters/" + name])["data"]

    base = read("skills.yaml")
    variants = read("skill-variants.yaml")
    definitions = read("index.yaml")["includes"]["monsters"]
    if base["version"] != PROFILE_VERSION or variants["version"] != PROFILE_VERSION or set(base["profiles"]) != set(definitions):
        raise ValueError("몬스터 스킬 원장 버전과 종별 등록 범위를 확인하세요.")
    species = {key: read(path) for key, path in definitions.items()}
    for identifier, entry in (*base["profiles"].items(), *variants["variants"].items()):
        if RISK_INPUT in entry or KNOWLEDGE in entry:
            raise ValueError(f"몬스터 전환 데이터는 승인된 지식 정책에서만 지정하세요. {identifier}")
        skills = entry[SKILLS]
        attrs = entry | species[identifier] if identifier in species else entry[ATTRIBUTES]
        if SPIRIT_ATTRIBUTE not in attrs or any(
            type(attrs[key]) is not int or attrs[key] < 1 for key in PLAYER_ATTRIBUTE_FIELD_NAMES if key in attrs
        ):
            raise ValueError(f"몬스터 기본 능력치를 확인하세요. {identifier}")
        weapon = entry.get("weaponDefinitionId")
        if not skills or any(
            k not in rules[SKILL_INDEX][INCLUDES][SKILLS] or type(v) is not int or v < 0
            for k, v in skills.items()
        ):
            raise ValueError("몬스터 보유 스킬과 레벨을 확인하세요.")
        for skill, level in skills.items():
            missing = growth_shortfalls(rules[SKILL_INDEX], skill, level, attrs, skills)
            if missing:
                raise ValueError(f"몬스터 성장 조건 미달 {identifier} {skill} Lv{level} {missing}")
        selected = entry.get(BATTLE_ACTION_LOADOUT)
        unlocked = unlocked_actions(
            rules[ACTIONS], skills, feeding_anatomy=entry[FEEDING_ANATOMY],
            learned=learned_actions(entry),
        )
        if (not isinstance(selected, list) or not all(isinstance(key, str) for key in selected)
                or not ActionLoadout(tuple(selected)).is_valid_for(unlocked, rules[SKILL_INDEX][LOADOUT_LIMIT])):
            raise ValueError(f"몬스터 액션슬롯을 확인하세요. {identifier}")
        if bool(weapon) != bool(skills.get("longsword_technique")) or (
            weapon
            and (entry.get("baseSpecies") != GIANT_SPECIES or rules["craft"][weapon]["category"] != LONGSWORD_CATEGORY)
        ):
            raise ValueError("몬스터 무기와 검술 조합을 확인하세요.")
    originals, forms = base["profiles"], variants["variants"]
    if KNOWLEDGE_PATH in files:
        document = yaml.safe_load(files[KNOWLEDGE_PATH])[DATA]
        policy = compile_policy(document, rules[ACTIONS])
        validate_reserve_profiles(document.get(RESERVE_PROFILES, {}), policy)
        originals, forms = apply_profiles(originals, forms, species, document.get(OVERLAYS, {}), policy, rules[ACTIONS])
    return originals, forms, species


def validate_encounters(encounters):
    base, variants, _ = profiles()
    for encounter in encounters.values():
        species = encounter["speciesId"]
        variant = encounter.get("skillVariantId")
        if species not in base or (
            variant is not None and variants.get(variant, {}).get("baseSpecies") != species
        ):
            raise ValueError("조우의 종과 스킬 변형을 확인하세요.")
