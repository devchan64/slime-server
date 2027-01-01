"""지식 입문과 성장을 검사한다. 카드·전수·결제는 호출자가 처리한다."""
from collections.abc import Mapping
from dataclasses import dataclass
from graphlib import TopologicalSorter
from types import MappingProxyType

from app.domain.player_precision import PLAYER_ATTRIBUTE_FIELD_NAMES, total_growth_cost
from app.domain.skill_growth import CURVES

KNOWLEDGE_DOCUMENT = "config.knowledge.index"
KNOWLEDGE = "knowledgeLevels"
BASELINES = "knowledgeGrowthBaselines"
MIGRATION = "knowledgeMigration"
DEFINITIONS = "definitions"
IDENTIFIER = "knowledgeId"
ENTRY = "entryRequirements"
GROWTH = "growthRequirements"
AFTER_THREE = "afterThree"
# 등록한 곡선은 모두 단조 증가한다. 0단계에서는 입문 하한만 적용한다.
KNOWLEDGE_CURVES = {**CURVES, AFTER_THREE: lambda n: int(n >= 4)}


@dataclass(frozen=True)
class KnowledgePath:
    attributes: dict[str, int]
    prerequisites: dict[str, int]
    total_sp: int


@dataclass(frozen=True)
class KnowledgeRule:
    entry: Mapping[str, int]
    growth: Mapping[str, str]


class KnowledgeCatalog:
    """발행 전 전체 참조를 검사하고 호출자의 편집 중인 원본과 분리한다."""

    def __init__(self, document: dict):
        definitions = document.get(DEFINITIONS) if isinstance(document, dict) else None
        if not isinstance(definitions, list) or not definitions:
            raise ValueError("지식 정의 목록이 필요합니다.")
        rules = {}
        for item in definitions:
            key = item.get(IDENTIFIER) if isinstance(item, dict) else None
            if not isinstance(key, str) or not key.strip() or key in rules or key in PLAYER_ATTRIBUTE_FIELD_NAMES:
                raise ValueError(f"중복 또는 잘못된 지식 ID {key}")
            entry = item.get(ENTRY)
            growth = item.get(GROWTH)
            if not isinstance(entry, dict) or not isinstance(growth, dict) or not growth:
                raise ValueError(f"입문 또는 성장 조건 누락 {key}")
            if any(type(v) is not int or v <= 0 for v in entry.values()):
                raise ValueError(f"입문 단계 오류 {key}")
            if any(not isinstance(v, str) or v not in KNOWLEDGE_CURVES for v in growth.values()):
                raise ValueError(f"성장 곡선 오류 {key}")
            rules[key] = KnowledgeRule(MappingProxyType(entry.copy()), MappingProxyType(growth.copy()))

        graph = TopologicalSorter()
        for key, rule in rules.items():
            prerequisites = rule.entry.keys() | (rule.growth.keys() - PLAYER_ATTRIBUTE_FIELD_NAMES)
            if not prerequisites <= rules.keys():
                raise ValueError(f"미등록 선행 지식 {key}")
            graph.add(key, *prerequisites)
        self._order = tuple(graph.static_order())
        self.rules = MappingProxyType(rules)

    def requirements(self, key: str, target: int) -> dict[str, int]:
        """입문과 모든 승급에 적용할 직접 하한을 계산한다."""
        if key not in self.rules or type(target) is not int or target < 0:
            raise ValueError(f"지식 또는 목표 단계 오류 {key} {target}")
        rule = self.rules[key]
        result = dict(rule.entry)
        if target:
            for field, curve in rule.growth.items():
                value = KNOWLEDGE_CURVES[curve](target)
                if value > result.get(field, 0):
                    result[field] = value
        return result

    def path(self, key: str, target: int) -> KnowledgePath:
        """공유 선행은 가장 높은 단계만 센다. 총 SP는 기준선 0인 안내용 값이다."""
        self.requirements(key, target)
        levels = {key: target}
        attributes = {}
        for current in reversed(self._order):
            if current not in levels:
                continue
            for field, amount in self.requirements(current, levels[current]).items():
                values = attributes if field in PLAYER_ATTRIBUTE_FIELD_NAMES else levels
                values[field] = max(amount, values.get(field, 0))
        cost = sum(total_growth_cost(n) for n in levels.values())
        del levels[key]
        return KnowledgePath(attributes, levels, cost)

    def shortfalls(self, key: str, target: int, attributes: dict, levels: dict) -> dict:
        """신규 지급과 승급의 직접 조건을 검사한다. 미보유와 보유 0은 구별한다."""
        missing = {}
        for field, minimum in self.requirements(key, target).items():
            source = attributes if field in PLAYER_ATTRIBUTE_FIELD_NAMES else levels
            current = source.get(field)
            if current is None or current < minimum:
                missing[field] = dict(current=current, required=minimum)
        return missing
