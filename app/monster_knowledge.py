"""승인 목록에 있는 기존 프로필만 메모리에서 전환한다. 편성·정찰 기준은 원본에 고정한다."""
from copy import deepcopy

from app.domain.knowledge import KNOWLEDGE
from app.domain.player_precision import ATTRIBUTES
from app.domain.skill_growth import SKILLS
from app.domain.skill_loadout import (
    ActionSource, FEEDING_ANATOMY, LEARNED_ACTIONS, RULE_VERSION, SOURCE_ID, SOURCE_KIND,
    learned_actions, unlocked_actions,
)
from app.domain.swordplay import BODY_GUARD
from app.learning_policy import fingerprint
from app.longsword_identifiers import BATTLE_ACTION_LOADOUT

RESERVE_PROFILES = "reserveProfiles"
OVERLAYS = "monsterProfiles"
PROFILE_HASH = "profileHash"
SOURCES = "actionSources"
RISK_INPUT = "observationBaseline"
BASE_SPECIES = "baseSpecies"


def profile_hash(entry, species):
    return fingerprint(dict(profile=entry, species=species))


def convert_profile(identifier, entry, species, spec, policy, actions):
    """선행 지식은 전투 스킬에 추가하지 않는다. 미편성 권리는 이관 당시의 증거로만 보존한다."""
    if not isinstance(spec, dict) or spec.get(PROFILE_HASH) != profile_hash(entry, species):
        raise ValueError(f"몬스터 이관 기준 변경 {identifier}")
    levels = spec.get(KNOWLEDGE)
    sources = spec.get(SOURCES)
    if (not isinstance(levels, dict) or not isinstance(sources, dict)
            or set(sources) != set(entry[BATTLE_ACTION_LOADOUT]) - {BODY_GUARD}):
        raise ValueError(f"지식 또는 편성 근거 누락 {identifier}")
    for skill, level in entry[SKILLS].items():
        if skill not in policy.mapping or levels.get(policy.mapping[skill]) != level:
            raise ValueError(f"기존 숙련 불일치 {identifier} {skill}")
    attrs = entry[ATTRIBUTES] if BASE_SPECIES in entry else entry | species
    for key, level in levels.items():
        if key not in policy.lessons.knowledge.rules or type(level) is not int or level < 0:
            raise ValueError(f"잘못된 시작 지식 {identifier} {key}")
    for key, level in levels.items():
        missing = policy.lessons.knowledge.shortfalls(key, level, attrs, levels)
        if missing:
            raise ValueError(f"지식 선행 미달 {identifier} {key} {missing}")
    feeding = entry[FEEDING_ANATOMY]
    rights = policy.lessons.starting_rights(identifier, levels, attrs, feeding,
                                            {key: ActionSource(value) for key, value in sources.items()})
    existing = learned_actions(entry)
    previous = unlocked_actions(actions, entry[SKILLS], feeding_anatomy=feeding, learned=existing)
    if not rights.keys() <= previous.keys():
        raise ValueError(f"기존 권리 밖의 액션 {identifier}")
    for key in previous.keys() - rights.keys() - {BODY_GUARD}:
        rights[key] = deepcopy(existing[key]) if existing is not None else {
            SOURCE_KIND: ActionSource.LEGACY.value, SOURCE_ID: spec[PROFILE_HASH], RULE_VERSION: policy.version,
        }
    if existing is not None:
        rights = deepcopy(dict(existing)) | rights
    # 전투용 호환 키의 단계는 지식에서 읽고 정찰은 전환 직전 입력으로 평가한다.
    combat_levels = {skill: levels[policy.mapping[skill]] for skill in entry[SKILLS]}
    return entry | {KNOWLEDGE: dict(levels), SKILLS: combat_levels,
                    LEARNED_ACTIONS: rights, RISK_INPUT: deepcopy(entry)}


def apply_profiles(base, variants, species, overlays, policy, actions):
    """전체 후보가 통과한 뒤에만 새 프로필 모음을 반환한다. 신규 종과 변형 등록은 받지 않는다."""
    if not isinstance(overlays, dict):
        raise ValueError("몬스터 이관 대상을 확인하세요.")
    updated, forms = dict(base), dict(variants)
    for identifier, spec in overlays.items():
        if (identifier in base) == (identifier in variants):
            raise ValueError(f"미등록 또는 중복 이관 대상 {identifier}")
        target = updated if identifier in base else forms
        entry = target[identifier]
        parent = entry.get(BASE_SPECIES, identifier)
        if parent not in species:
            raise ValueError(f"기본종 누락 {identifier}")
        target[identifier] = convert_profile(identifier, entry, species[parent], spec, policy, actions)
    return updated, forms

def validate_reserve_profiles(profiles, policy):
    """배치 보류 개체는 전수 조건만 검증하고 조우와 전투 목록에 추가하지 않는다."""
    if not isinstance(profiles, dict):
        raise ValueError("보류 프로필 목록을 확인하세요.")
    for name, entry in profiles.items():
        if not isinstance(entry, dict):
            raise ValueError(f"보류 프로필 형식 오류 {name}")
        levels = entry.get(KNOWLEDGE)
        attributes = entry.get(ATTRIBUTES)
        sources = entry.get(SOURCES)
        if (not isinstance(levels, dict) or not levels or not isinstance(attributes, dict)
                or not isinstance(sources, dict) or not sources
                or any(type(value) is not int or value < 1 for value in attributes.values())):
            raise ValueError(f"보류 프로필 누락 {name}")
        routes = {action: ActionSource(source) for action, source in sources.items()}
        policy.lessons.starting_rights(name, levels, attributes, entry.get(FEEDING_ANATOMY, False), routes)
