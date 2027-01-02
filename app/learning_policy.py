"""발행된 정책과 이관 표식이 모두 일치하는 기록에서만 지식 쓰기를 허용한다."""
from copy import deepcopy
from functools import lru_cache

import yaml

from app import rule_codes
from app.domain.learning_policy import (
    MAPPING_VERSION, POLICY_HASH, MAPPING_HASH, MAPPING, ACTION_MAPPING, LESSONS, CARD_EXERCISES,
    STUDIES, FORMAT_VERSION, PREVIOUS_HASH, START_PROFILES, START_SCOPE, SEASON_RESTART, START_SCOPES,
    LearningPolicy, compile_policy,
)
from app.domain.learning_record import fingerprint as fingerprint
from app.content_release import collect
from app.domain.action_practice import CARD, EDITION, FACILITY, NAMES, LOCATIONS
from app.domain.action_learning import OPPORTUNITIES
from app.domain.battle_skills import ACTIONS
from app.domain.knowledge import BASELINES, KNOWLEDGE, MIGRATION
from app.domain.player import DATA, VERSION
from app.domain.player_precision import ATTRIBUTES
from app.domain.skill_growth import SKILLS
from app.domain.skill_loadout import ActionSource, LEARNED_ACTIONS, learned_actions
from app.longsword_identifiers import BATTLE_ACTION_LOADOUT, BATTLE_SKILL_LOADOUT
from app.item_catalog import catalog
from app.rule_errors import require

SKILL_BASELINES = "skillGrowthBaselines"
KNOWLEDGE_PATH = "ledger/skills/knowledge.yaml"
@lru_cache(maxsize=1)
def published_policy() -> LearningPolicy | None:
    raw = collect().get(KNOWLEDGE_PATH)
    if raw is None:
        return None
    return compile_policy(yaml.safe_load(raw)[DATA], catalog()[ACTIONS])


def initialize_learning(data: dict, scope: str) -> None:
    """생성 직후에만 승인된 시작 숙련을 고정한다. 기본 방어 외 동작은 전수 사건을 기다린다."""
    policy = published_policy()
    if policy is None or scope not in policy.starts:
        return
    expected = policy.starts[scope]
    require(not any(key in data for key in (MIGRATION, KNOWLEDGE, BASELINES, LEARNED_ACTIONS, OPPORTUNITIES,
                                            BATTLE_ACTION_LOADOUT))
            and data.get(BATTLE_SKILL_LOADOUT) == []
            and fingerprint(data[SKILLS]) == fingerprint(expected)
            and fingerprint(data[SKILL_BASELINES]) == fingerprint(expected),
            rule_codes.INVALID_PROGRESSION, "승인된 시작 지식과 캐릭터 구성이 다릅니다.")
    levels = {policy.mapping[key]: level for key, level in expected.items()}
    for key, level in levels.items():
        require(not policy.lessons.knowledge.shortfalls(key, level, data[ATTRIBUTES], levels),
                rule_codes.SKILL_GROWTH_REQUIRED, "시작 지식의 선행 조건을 확인하세요.")
    marker = {
        VERSION: FORMAT_VERSION, MAPPING_VERSION: policy.version, MAPPING_HASH: fingerprint(policy.mapping),
        POLICY_HASH: policy.release_hash, PREVIOUS_HASH: fingerprint(data), START_SCOPE: scope,
    }
    data.update({KNOWLEDGE: levels, BASELINES: levels.copy(), MIGRATION: marker,
                 LEARNED_ACTIONS: {}, BATTLE_ACTION_LOADOUT: []})


def readable_policy(data: dict) -> LearningPolicy | None:
    """발행본이 없거나 달라지면 보유 권리와 기존 전투만 읽고 새 전수는 중단한다."""
    if MIGRATION not in data:
        return None
    marker = data[MIGRATION]
    require(isinstance(marker, dict) and isinstance(data.get(KNOWLEDGE), dict)
            and isinstance(data.get(BASELINES), dict) and learned_actions(data) is not None,
            rule_codes.INVALID_PROGRESSION, "이관된 학습 기록을 확인하세요.")
    policy = published_policy()
    if (policy and marker.get(VERSION) == FORMAT_VERSION
            and marker.get(MAPPING_VERSION) == policy.version
            and marker.get(MAPPING_HASH) == fingerprint(policy.mapping)
            and marker.get(POLICY_HASH) == policy.release_hash):
        return policy
    return None


def policy_for(data: dict) -> LearningPolicy | None:
    """쓰기 경로에서 이관된 기록이 구형 스킬 판정으로 돌아가지 않게 한다."""
    policy = readable_policy(data)
    require(MIGRATION not in data or policy is not None, rule_codes.INVALID_PROGRESSION,
            "이관 버전과 지식 정책을 확인하세요.")
    return policy


def grant_skill(data: dict, skill: str, level: int, *, lesson: tuple[str | None, str, str] | None = None,
                card_use: tuple[str, str, str, int] | None = None) -> bool:
    """호출자의 저장 트랜잭션에서 지급한다. 동반 액션과 과제 검증 실패 시 원본을 유지한다."""
    owned = skill in data[SKILLS]
    if owned and (not lesson or MIGRATION not in data):
        return False
    policy = policy_for(data)
    # 별도 교습 과목은 일반 성장 목록에 복제하지 않고 교습과 같은 기준선으로 입문한다.
    if card_use and (published := published_policy()) and skill in published.studies:
        require(policy and level == 0, rule_codes.INVALID_PROGRESSION, "지식 이관 상태를 확인하세요.")
        require(skill not in data[KNOWLEDGE] and skill not in data[BASELINES],
                rule_codes.SKILL_ALREADY_LEARNED, "이미 습득한 지식입니다.")
        missing = policy.lessons.knowledge.shortfalls(skill, level, data[ATTRIBUTES], data[KNOWLEDGE])
        require(not missing, rule_codes.SKILL_GROWTH_REQUIRED, "입문에 필요한 지식을 확인하세요.")
        data[KNOWLEDGE][skill] = data[BASELINES][skill] = level
        return True
    baseline = level
    if policy:
        key = policy.knowledge_id(skill)
        if owned:
            # 교본으로 먼저 입문한 경우에도 첫 수업을 허용한다. 이미 지불한 성장 횟수는 보존한다.
            if lesson[2] in data[LEARNED_ACTIONS]:
                return False
            current = data[SKILLS][skill]
            start = data.get(SKILL_BASELINES, {}).get(skill, 1)
            require(data[KNOWLEDGE].get(key) == current and data[BASELINES].get(key) == start
                    and type(current) is int and type(start) is int and 0 <= start <= current,
                    rule_codes.INVALID_PROGRESSION, "기존 수업의 숙련과 기준선을 확인하세요.")
            level = max(level, current)
            baseline = start + level - current
        else:
            require(key not in data[KNOWLEDGE], rule_codes.SKILL_ALREADY_LEARNED, "이미 습득한 지식입니다.")
        missing = policy.lessons.knowledge.shortfalls(key, level, data[ATTRIBUTES], data[KNOWLEDGE])
        require(not missing, rule_codes.SKILL_GROWTH_REQUIRED, "입문에 필요한 지식을 확인하세요.")
        staged = dict(data)
        staged[KNOWLEDGE] = data[KNOWLEDGE] | {key: level}
        staged[BASELINES] = data[BASELINES] | {key: baseline}
        staged[LEARNED_ACTIONS] = dict(data[LEARNED_ACTIONS])
        staged[OPPORTUNITIES] = deepcopy(data.get(OPPORTUNITIES, {}))
        if lesson:
            recipient, event, action = lesson
            require(recipient, rule_codes.PLAYER_REQUIRED, "수업 대상을 확인하세요.")
            require(policy.lessons.rules[action].knowledge == key,
                    rule_codes.INVALID_SKILL, "수업과 동작의 지식이 다릅니다.")
            policy.lessons.offer(staged, recipient, ActionSource.LESSON, event, [action])
            policy.lessons.complete(staged, recipient, event, action, ActionSource.LESSON)
        if card_use and level == 0:
            player, event, card, edition = card_use
            action = policy.exercises.get(card, {}).get(edition)
            if action:
                require(policy.lessons.rules[action].knowledge == key,
                        rule_codes.INVALID_SKILL, "교본과 실습의 지식이 다릅니다.")
                policy.lessons.offer(staged, player, ActionSource.CARD, event, [action])
                staged[OPPORTUNITIES][event].update({CARD: card, EDITION: edition})
        data.update(staged)
    data[SKILLS][skill] = level
    data.setdefault(SKILL_BASELINES, {})[skill] = baseline
    return True


def battle_choices(data: dict, recipient: str) -> list[dict]:
    """해당 캐릭터가 현재 복기할 수 있는 조우와 동작만 반환한다."""
    from app.domain.action_learning import ACTION_IDS, RECIPIENT, SELECTED
    from app.domain.skill_loadout import RULE_VERSION, SOURCE_KIND

    policy = policy_for(data)
    if policy is None:
        return []
    choices = []
    for event, offer in data.get(OPPORTUNITIES, {}).items():
        if (offer[SOURCE_KIND] != ActionSource.BATTLE or offer[RECIPIENT] != recipient
                or offer[RULE_VERSION] != policy.version or SELECTED in offer):
            continue
        available = [key for key in offer[ACTION_IDS] if key not in data[LEARNED_ACTIONS]
                     and key in policy.lessons.rules and policy.lessons.eligible(data, key)]
        if available:
            choices.append(dict(battleId=event, actionIds=available))
    return choices


def learn_from_battle(data: dict, recipient: str, battle_id: str, action_id: str) -> dict:
    """잠금과 중복 요청 검사는 상위 명령이 맡는다. 다른 요청으로 이미 선택한 전투는 거절한다."""
    policy = policy_for(data)
    require(policy is not None, rule_codes.SKILL_ACTION_UNAVAILABLE, "전투 복기를 사용할 수 없습니다.")
    granted = policy.lessons.complete(data, recipient, battle_id, action_id, ActionSource.BATTLE)
    require(granted, rule_codes.SKILL_ALREADY_LEARNED, "이미 복기를 마친 전투입니다.")
    return dict(battleId=battle_id, actionId=action_id)
