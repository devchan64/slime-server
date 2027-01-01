"""캐릭터의 다음 성장과 몬스터의 현재 숙련을 같은 최소 조건으로 검사한다."""
from graphlib import TopologicalSorter

from app.domain.player_precision import PLAYER_ATTRIBUTE_FIELD_NAMES

INDEX_DOCUMENT = "config.skills.index"
INCLUDES = "includes"
SKILLS = "skills"
REQUIREMENTS = "growthRequirements"
# 모든 곡선은 목표 레벨에 대해 단조 증가하므로 프로필은 보유 최고 단계만 검사한다.
CURVES = {
    "half": lambda level: (level + 1) // 2,
    "third": lambda level: (level + 2) // 3,
    "spellControl": lambda level: 2 + (level - 1) // 3,
    "heavyWeapon": lambda level: max(1, level - 1),
    "spellPower": lambda level: max(2, level - 1),
    "advanced": lambda level: (level - 1) // 3,
}


def validate_growth_rules(index: dict) -> None:
    """조건이 없는 항목과 정의 누락을 구분하고 순환 선행 관계는 발행 전에 거절한다."""
    if not isinstance(index, dict) or not isinstance(index.get(INCLUDES), dict):
        raise ValueError("스킬 색인 형식을 확인하세요.")
    rules = index.get(REQUIREMENTS)
    skills = index[INCLUDES].get(SKILLS)
    if not isinstance(skills, dict) or not skills or set(skills).intersection(PLAYER_ATTRIBUTE_FIELD_NAMES):
        raise ValueError("스킬 등록 목록과 능력치 이름을 확인하세요.")
    if not isinstance(rules, dict) or rules.keys() != skills.keys():
        raise ValueError("등록 스킬과 성장 조건 목록이 다릅니다.")
    graph = TopologicalSorter()
    for skill, requirements in rules.items():
        if not isinstance(requirements, dict) or not requirements:
            raise ValueError(f"성장 조건 누락 {skill}")
        for key, curve in requirements.items():
            if key not in PLAYER_ATTRIBUTE_FIELD_NAMES and key not in skills:
                raise ValueError(f"미등록 성장 조건 {skill} → {key}")
            if not isinstance(curve, str) or curve not in CURVES:
                raise ValueError(f"미등록 성장 곡선 {skill} → {curve}")
        graph.add(skill, *(key for key in requirements if key in skills))
    graph.prepare()


def level_requirements(index: dict, skill: str, target: int) -> dict[str, int]:
    """0레벨 습득은 기존 지급 정책에 맡기고 1부터 최소 능력치와 선행 숙련을 반환한다."""
    if target == 0:
        return {}
    return {
        key: required for key, curve in index[REQUIREMENTS][skill].items()
        if (required := CURVES[curve](target)) > 0
    }


def growth_shortfalls(index: dict, skill: str, target: int, attributes: dict, levels: dict) -> dict:
    """요구값이 정수이므로 영구 능력치의 정수부만 비교한다. 장비와 전투 슬롯은 읽지 않는다."""
    missing = {}
    for key, required in level_requirements(index, skill, target).items():
        source = attributes if key in PLAYER_ATTRIBUTE_FIELD_NAMES else levels
        current = source.get(key, 0)
        if current < required:
            missing[key] = dict(current=current, required=required)
    return missing
