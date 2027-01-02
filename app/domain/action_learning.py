"""신뢰한 서버 사건만 전수 근거로 등록한다. 요청 본문의 출처나 완료 주장은 받지 않는다."""
from dataclasses import dataclass
from types import MappingProxyType

from app.domain import rule_codes
from app.domain.battle_skills import REQUIRED_LEVEL, REQUIRES_FEEDING_ANATOMY, SKILL_ID
from app.domain.knowledge import KnowledgeCatalog, KNOWLEDGE
from app.domain.player_precision import ATTRIBUTES, PLAYER_ATTRIBUTE_FIELD_NAMES
from app.domain.skill_loadout import (
    ActionSource, FEEDING_ANATOMY, LEARNED_ACTIONS, RULE_VERSION, SOURCE_ID, SOURCE_KIND,
    learned_actions,
)
from app.domain.swordplay import BODY_GUARD
from app.domain.rule_errors import require

OPPORTUNITIES = "actionOpportunities"
ACTION_IDS = "actionIds"
RECIPIENT = "recipientId"
SELECTED = "selectedActionId"
ACTION_ID = "actionId"
ROUTES = "routes"
REQUIRED = "required"
MINIMUMS = "minimumAttributes"
PROFILE_SOURCES = frozenset((ActionSource.INNATE, ActionSource.HABIT, ActionSource.TRANSMISSION))


@dataclass(frozen=True)
class ActionRule:
    knowledge: str
    minimum: int
    feeding: bool
    attributes: tuple[tuple[str, int], ...]
    routes: frozenset[ActionSource]


class ActionLessons:
    """전수 가능한 경로와 수치 조건을 실행 정의에 연결한다. 기본 방어에는 전수 규칙이 없다."""

    def __init__(self, knowledge: KnowledgeCatalog, actions: dict, mapping: dict[str, str],
                 definitions: list[dict], version: int):
        if type(version) is not int or version <= 0 or not isinstance(definitions, list):
            raise ValueError("전수 정책 버전과 정의를 확인하세요.")
        rules = {}
        for spec in definitions:
            key = spec.get(ACTION_ID) if isinstance(spec, dict) else None
            if not isinstance(key, str) or key not in actions or key in rules or key == BODY_GUARD:
                raise ValueError(f"중복 또는 미등록 전수 대상 {key}")
            action = actions[key]
            owner = mapping.get(action[SKILL_ID])
            minimum = action[REQUIRED_LEVEL]
            if owner not in knowledge.rules or type(minimum) is not int or minimum < 1:
                raise ValueError(f"잘못된 전수 지식 {key}")
            attributes = spec.get(MINIMUMS)
            routes = spec.get(ROUTES)
            if not isinstance(attributes, dict) or any(
                field not in PLAYER_ATTRIBUTE_FIELD_NAMES or type(n) is not int or n < 1
                for field, n in attributes.items()
            ):
                raise ValueError(f"잘못된 전수 능력치 {key}")
            if not isinstance(routes, list) or not routes or not all(isinstance(r, str) for r in routes):
                raise ValueError(f"전수 경로 누락 {key}")
            sources = frozenset(ActionSource(r) for r in routes)
            if len(sources) != len(routes) or ActionSource.LEGACY in sources:
                raise ValueError(f"전수 경로를 확인하세요. {key}")
            rules[key] = ActionRule(owner, minimum, action[REQUIRES_FEEDING_ANATOMY],
                                    tuple(attributes.items()), sources)
        if rules.keys() != actions.keys() - {BODY_GUARD}:
            raise ValueError("전수 경로와 실행 액션의 목록이 다릅니다.")
        self.rules = MappingProxyType(rules)
        self.version = version
        self.knowledge = knowledge

    def shortfalls(self, data: dict, action: str) -> dict:
        """전수와 조회에서 같은 하한을 쓴다. 능력치가 겹치면 높은 쪽만 안내한다."""
        rule = self.rules[action]
        levels = data[KNOWLEDGE]
        attributes = data[ATTRIBUTES]
        missing = self.knowledge.shortfalls(rule.knowledge, rule.minimum, attributes, levels)
        if levels.get(rule.knowledge, -1) < rule.minimum:
            missing[rule.knowledge] = dict(current=levels.get(rule.knowledge), required=rule.minimum)
        for field, minimum in rule.attributes:
            if attributes.get(field, 0) < minimum and minimum > missing.get(field, {}).get(REQUIRED, 0):
                missing[field] = dict(current=attributes.get(field), required=minimum)
        if rule.feeding and data.get(FEEDING_ANATOMY) is not True:
            missing[FEEDING_ANATOMY] = dict(current=False, required=True)
        return missing

    def eligible(self, data: dict, action: str) -> bool:
        return not self.shortfalls(data, action)

    def starting_rights(self, profile_id: str, levels: dict, attributes: dict,
                        feeding_anatomy: bool, sources: dict[str, ActionSource]) -> dict:
        """프로필 작성 시 명시된 전승만 검증한다. 호출자의 원본이나 편성을 고치지 않는다."""
        if not isinstance(profile_id, str) or not profile_id.strip() or type(feeding_anatomy) is not bool:
            raise ValueError("프로필 ID와 신체 구조를 확인하세요.")
        for key, level in levels.items():
            if self.knowledge.shortfalls(key, level, attributes, levels):
                raise ValueError(f"선행 미달 {profile_id} {key}")
        state = {KNOWLEDGE: levels, ATTRIBUTES: attributes, FEEDING_ANATOMY: feeding_anatomy}
        receipts = {}
        for key, source in sources.items():
            if (not isinstance(source, ActionSource) or source not in PROFILE_SOURCES
                    or key not in self.rules or source not in self.rules[key].routes
                    or not self.eligible(state, key)):
                raise ValueError(f"시작 전수 조건 미달 {profile_id} {key}")
            receipts[key] = {SOURCE_KIND: source.value, SOURCE_ID: profile_id, RULE_VERSION: self.version}
        return receipts

    def offer(self, data: dict, recipient: str, source: ActionSource, event: str, actions: list[str]) -> None:
        """카드 소비·교습 개시·정상 전투 정산에서 호출한다. 전투당 한 선택지만 확정한다."""
        if (not isinstance(source, ActionSource) or not isinstance(recipient, str) or not recipient.strip()
                or not isinstance(event, str) or not event.strip() or not actions
                or len(set(actions)) != len(actions)
                or (source != ActionSource.BATTLE and len(actions) != 1)):
            raise ValueError("전수 사건과 대상을 확인하세요.")
        for key in actions:
            if key not in self.rules or source not in self.rules[key].routes:
                raise ValueError(f"허용하지 않은 전수 경로 {key}")
        receipt = {SOURCE_KIND: source.value, SOURCE_ID: event, RULE_VERSION: self.version,
                   RECIPIENT: recipient, ACTION_IDS: list(actions)}
        previous = data.get(OPPORTUNITIES, {}).get(event)
        if previous is not None:
            require(all(previous.get(k) == v for k, v in receipt.items()),
                    rule_codes.IDEMPOTENCY_CONFLICT, "이미 사용한 전수 사건입니다.")
            return
        if source == ActionSource.BATTLE:
            require(all(self.eligible(data, key) for key in actions),
                    rule_codes.SKILL_GROWTH_REQUIRED, "전투 복기 조건을 확인하세요.")
        data.setdefault(OPPORTUNITIES, {})[event] = receipt

    def complete(self, data: dict, recipient: str, event: str, action: str, source: ActionSource) -> bool:
        """서버가 실습 성공·복기 선택·프로필 근거를 확인한 뒤 잠긴 학습자 기록에서 호출한다."""
        offer = data.get(OPPORTUNITIES, {}).get(event)
        require(offer and offer[RECIPIENT] == recipient and offer[SOURCE_KIND] == source
                and action in offer[ACTION_IDS], rule_codes.SKILL_ACTION_UNAVAILABLE,
                "전수받을 수 없는 동작입니다.")
        if SELECTED in offer:
            require(offer[SELECTED] == action, rule_codes.IDEMPOTENCY_CONFLICT, "이미 선택한 전수 사건입니다.")
            return False
        learned = learned_actions(data)
        require(learned is not None and offer[RULE_VERSION] == self.version
                and action in self.rules and source in self.rules[action].routes,
                rule_codes.STATE_CHANGED, "전수 정책을 다시 확인하세요.")
        require(action not in learned, rule_codes.SKILL_ALREADY_LEARNED, "이미 익힌 동작입니다.")
        require(self.eligible(data, action), rule_codes.SKILL_GROWTH_REQUIRED, "전수 조건을 확인하세요.")
        receipt = {key: offer[key] for key in (SOURCE_KIND, SOURCE_ID, RULE_VERSION)}
        data[LEARNED_ACTIONS][action] = receipt
        offer[SELECTED] = action
        return True
