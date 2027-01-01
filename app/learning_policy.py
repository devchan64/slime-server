"""발행된 정책과 이관 표식이 모두 일치하는 기록에서만 지식 쓰기를 허용한다."""
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache

import yaml

from app import rule_codes
from app.domain import game_states, story_regions
from app.domain.learning_record import fingerprint as fingerprint
from app.content_release import collect
from app.domain.action_practice import CARD, EDITION, DRILLS, FACILITY, NAMES, LOCATIONS, LANGUAGES, validate_drills
from app.domain.action_learning import ActionLessons, OPPORTUNITIES
from app.domain.battle_skills import ACTIONS, SKILL_ID
from app.domain.knowledge import BASELINES, KNOWLEDGE, MIGRATION, KnowledgeCatalog
from app.domain.player import DATA, VERSION
from app.domain.player_precision import ATTRIBUTES
from app.domain.skill_growth import SKILLS
from app.domain.skill_loadout import ActionSource, LEARNED_ACTIONS, learned_actions
from app.longsword_identifiers import BATTLE_ACTION_LOADOUT, BATTLE_SKILL_LOADOUT
from app.item_catalog import catalog
from app.rule_errors import require

SKILL_BASELINES = "skillGrowthBaselines"
KNOWLEDGE_PATH = "ledger/skills/knowledge.yaml"
MAPPING_VERSION = "mappingVersion"
POLICY_HASH = "policyHash"
MAPPING_HASH = "mappingHash"
MAPPING = "legacyMapping"
ACTION_MAPPING = "actionKnowledge"
LESSONS = "actionLessons"
CARD_EXERCISES = "cardExercises"
STUDIES = "independentStudies"
FORMAT_VERSION = 1
PREVIOUS_HASH = "previousHash"
START_PROFILES = "startingKnowledge"
START_SCOPE = "startScope"
SEASON_RESTART = "seasonRestart"
START_SCOPES = frozenset((story_regions.GARAM, *story_regions.EXTRA_STORIES, game_states.WORLD_STORY, SEASON_RESTART))


@dataclass(frozen=True)
class LearningPolicy:
    version: int
    mapping: dict[str, str]
    lessons: ActionLessons
    exercises: dict[str, dict[int, str]]

    studies: dict[str, dict] = field(default_factory=dict)

    drills: dict = field(default_factory=dict)
    release_hash: str | None = None
    starts: dict[str, dict[str, int]] = field(default_factory=dict)

    def __post_init__(self):
        validate_drills(self.drills, self.lessons)
        if not isinstance(self.starts, dict) or not self.starts.keys() <= START_SCOPES:
            raise ValueError("시작 지식 적용 범위를 확인하세요.")
        for scope, levels in self.starts.items():
            if (not isinstance(levels, dict) or not levels or not levels.keys() <= self.mapping.keys()
                    or any(type(level) is not int or level < 0 for level in levels.values())):
                raise ValueError(f"시작 숙련 대응과 단계를 확인하세요. {scope}")
        if not isinstance(self.studies, dict):
            raise ValueError("독립 지식 교습표가 필요합니다.")
        for key, subject in self.studies.items():
            if (key not in self.lessons.knowledge.rules or key in self.mapping.values()
                    or not isinstance(subject, dict) or not isinstance(subject.get(FACILITY), str)
                    or not subject[FACILITY].strip()):
                raise ValueError(f"독립 지식과 교습처를 확인하세요. {key}")
            for label in (NAMES, LOCATIONS):
                names = subject.get(label)
                if not isinstance(names, dict) or any(
                        not isinstance(names.get(lang), str) or not names[lang].strip() for lang in LANGUAGES):
                    raise ValueError(f"지식과 교습처 이름을 확인하세요. {key}")
        if (len(set(self.mapping.values())) != len(self.mapping)
                or not set(self.mapping.values()) <= self.lessons.knowledge.rules.keys()
                or self.version != self.lessons.version):
            raise ValueError("지식 대응표를 확인하세요.")
        for card, editions in self.exercises.items():
            if not card or not isinstance(editions, dict):
                raise ValueError("교본 판본별 실습을 확인하세요.")
            for edition, action in editions.items():
                rule = self.lessons.rules.get(action)
                if (type(edition) is not int or edition < 1 or not rule
                        or ActionSource.CARD not in rule.routes or rule.minimum != 1):
                    raise ValueError(f"잘못된 독습 과제 {card}")

    def knowledge_id(self, skill: str) -> str:
        require(skill in self.mapping, rule_codes.INVALID_SKILL, "아직 대응이 확정되지 않은 지식입니다.")
        return self.mapping[skill]


def compile_policy(document: dict, actions: dict) -> LearningPolicy:
    """발행 시와 로드 시 같은 정의를 사용한다. 전수 연결만으로 구 스킬 이관을 승인하지 않는다."""
    knowledge = KnowledgeCatalog(document)
    mapping = document.get(MAPPING)
    owners = document.get(ACTION_MAPPING)
    exercises = document.get(CARD_EXERCISES)
    version = document.get(MAPPING_VERSION)
    if not all(isinstance(section, dict) for section in (mapping, owners, exercises)):
        raise ValueError("이관 대응·전수 연결·교본 정의가 필요합니다.")
    if set(owners) != {action[SKILL_ID] for action in actions.values()}:
        raise ValueError("액션 지식 연결에 누락 또는 미등록 스킬이 있습니다.")
    if any(mapping[key] != owners[key] for key in mapping.keys() & owners.keys()):
        raise ValueError("전수와 이관의 지식 대응이 다릅니다.")
    lessons = ActionLessons(knowledge, actions, owners, document.get(LESSONS), version)
    studies = document.get(STUDIES, {})
    if isinstance(studies, dict) and set(studies).intersection(owners.values()):
        raise ValueError("액션 원본 스킬에 연결된 지식은 독립 교습할 수 없습니다.")
    # 신규 생성 승인 범위는 기존 캐릭터의 성장·전수 판정을 바꾸지 않는다.
    learning_rules = {key: value for key, value in document.items() if key != START_PROFILES}
    release_hash = fingerprint(dict(document=learning_rules, actions=actions))
    return LearningPolicy(version, mapping, lessons, exercises, studies, document.get(DRILLS, {}), release_hash,
                          deepcopy(document.get(START_PROFILES, {})))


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
