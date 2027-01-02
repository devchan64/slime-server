"""지식과 액션 정책을 파일이나 실행 카탈로그에 의존하지 않고 검증한다."""
from copy import deepcopy
from dataclasses import dataclass, field

from app.domain import game_states, story_regions, rule_codes
from app.domain.rule_errors import require
from app.domain.learning_record import fingerprint
from app.domain.action_practice import DRILLS, FACILITY, NAMES, LOCATIONS, LANGUAGES, validate_drills
from app.domain.action_learning import ActionLessons
from app.domain.battle_skills import SKILL_ID
from app.domain.knowledge import KnowledgeCatalog
from app.domain.skill_loadout import ActionSource

MAPPING_VERSION = "mappingVersion"
POLICY_HASH = "policyHash"
MAPPING_HASH = "mappingHash"
MAPPING = "legacyMapping"
ACTION_MAPPING = "actionKnowledge"
LESSONS = "actionLessons"
CARD_EXERCISES = "cardExercises"
STUDIES = "independentStudies"
ENTRY_LESSONS = "entryLessons"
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

    # 기존 성장 목록과 연결된 입문 수업은 0레벨 지급 후 목록에서 사라진다.
    entry_lessons: dict[str, dict] = field(default_factory=dict)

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
        mapped = set(self.mapping.values())
        if (not isinstance(self.entry_lessons, dict) or not self.entry_lessons.keys() <= mapped
                or self.studies.keys() & mapped):
            raise ValueError("독립 교습과 기존 지식 입문 경로를 구분하세요.")
        for key, subject in (self.studies | self.entry_lessons).items():
            if (key not in self.lessons.knowledge.rules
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


def card_editions(exercises: dict) -> dict:
    """관리 YAML의 문자열 판본과 코드에서 만든 정수 판본을 같은 키로 검사한다."""
    normalized = {}
    for card, editions in exercises.items():
        if not isinstance(editions, dict):
            raise ValueError("교본 판본 목록을 확인하세요.")
        versions = {}
        for value, action in editions.items():
            if isinstance(value, str) and value.isascii() and value.isdecimal() and not value.startswith("0"):
                value = int(value)
            if type(value) is not int or value < 1 or value in versions:
                raise ValueError(f"교본 판본 오류 {card}")
            versions[value] = action
        normalized[card] = versions
    return normalized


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
    return LearningPolicy(version, mapping, lessons, card_editions(exercises), studies, document.get(DRILLS, {}), release_hash,
                          deepcopy(document.get(START_PROFILES, {})), entry_lessons=document.get(ENTRY_LESSONS, {}))
