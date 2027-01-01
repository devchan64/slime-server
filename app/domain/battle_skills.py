"""공개 원장의 확정 스킬을 전투와 클라이언트가 함께 사용할 수 있는지 검사한다."""

from slime_engine.costs import BASIS_POINTS
from slime_engine.targeting import MAXIMUM_RANGE, MINIMUM_RANGE

from . import support_magic
from .common_actions import SELF_ACTIONS
from .action_points import AP_COST
from .equipment_slots import REQUIRED_TOOL
from .battle_stats import DRAIN, HEALING, LONGSWORD, POWER, REQUIRED_EQUIPMENT

SKILL_ACTIONS_DOCUMENT = "config.skills.actions"
ACTIONS = "actions"
SKILL_ID = "skillId"
NAME = "name"
STATUS = "status"
CONFIRMED_SKILL = "confirmed"
REQUIRED_LEVEL = "requiredLevel"
REQUIRES_FEEDING_ANATOMY = "requiresFeedingAnatomy"
DEFENSE_RATE = "defenseBasisPoints"
EFFECT = "effect"
MAGIC_DAMAGE = "magic_damage"
PHYSICAL_DAMAGE = "physical_damage"
PHYSICAL_DRAIN = "physical_drain"
PROTECT = "protect"
RALLY = "rally_guard"
SWAP = "swap_positions"
DAMAGE_EFFECTS = frozenset((PHYSICAL_DAMAGE, MAGIC_DAMAGE, PHYSICAL_DRAIN))
BATTLE_SKILL_EFFECTS = (*DAMAGE_EFFECTS, HEALING, PROTECT, RALLY, SWAP, *support_magic.EFFECTS, *SELF_ACTIONS)
LEGACY_TWO_HANDED_SWORD = "two_handed_sword"
MAX_SAFE_INTEGER = 2**53 - 1


def defense_rate(action: dict) -> int:
    """피해 계산과 안내에 사용하는 방어력 반영률이다. 명시한 0은 완전 관통이다."""
    return action.get(DEFENSE_RATE, BASIS_POINTS)


def _validate_action(action: dict) -> None:
    """미확정 동작은 조회에 필요한 식별자와 상태만 검사하고 전투 후보에서 제외한다."""
    if not isinstance(action, dict):
        raise ValueError("동작은 객체여야 합니다.")
    for field in (STATUS, SKILL_ID):
        if not isinstance(action.get(field), str) or not action[field].strip():
            raise ValueError(f"{field} 값이 필요합니다.")
    if action[STATUS] != CONFIRMED_SKILL:
        return
    if not isinstance(action.get(NAME), str) or not action[NAME].strip():
        raise ValueError("확정 동작 이름이 필요합니다.")
    if action.get(EFFECT) not in BATTLE_SKILL_EFFECTS:
        raise ValueError("지원하지 않는 전투 효과입니다.")
    if action.get(REQUIRED_EQUIPMENT) not in (None, LONGSWORD, LEGACY_TWO_HANDED_SWORD):
        raise ValueError("지원하지 않는 장비 조건입니다.")
    if REQUIRED_TOOL in action and (not isinstance(action[REQUIRED_TOOL], str) or not action[REQUIRED_TOOL].strip()):
        raise ValueError("사용할 도구의 품목 ID가 필요합니다.")
    if type(action.get(REQUIRES_FEEDING_ANATOMY)) is not bool:
        raise ValueError("섭식 기관 조건은 불리언이어야 합니다.")

    # 클라이언트가 정밀도 손실 없이 읽어야 한다. 공격 위력은 100%를 초과할 수 있다.
    for field in (REQUIRED_LEVEL, AP_COST, POWER, MINIMUM_RANGE, MAXIMUM_RANGE, DRAIN, DEFENSE_RATE):
        if field == DEFENSE_RATE and field not in action:
            continue
        minimum = 1 if field in (REQUIRED_LEVEL, AP_COST, POWER, MAXIMUM_RANGE) else 0
        if field == MAXIMUM_RANGE and action[EFFECT] in SELF_ACTIONS:
            minimum = 0
        maximum = BASIS_POINTS if field == DRAIN else MAX_SAFE_INTEGER
        value = action.get(field)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{field} 값은 {minimum}~{maximum} 사이의 정수여야 합니다.")
    if action[EFFECT] in support_magic.EFFECTS:
        if action[SKILL_ID] != support_magic.SKILLS[action[EFFECT]] or action[POWER] % BASIS_POINTS or action[DRAIN]:
            raise ValueError("지원 마법의 스킬·정수 감소량·흡혈을 확인하세요.")
    if action[MINIMUM_RANGE] > action[MAXIMUM_RANGE]:
        raise ValueError("최소 사거리는 최대 사거리를 초과할 수 없습니다.")


def validate_battle_skills(data: dict) -> None:
    """잘못된 문서의 발행을 막고 수정할 동작 ID를 오류에 남긴다."""
    if not isinstance(data, dict) or not isinstance(data.get(ACTIONS), dict):
        raise ValueError("스킬 동작 목록은 객체여야 합니다.")
    for key, action in data[ACTIONS].items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("빈 동작 ID는 사용할 수 없습니다.")
        try:
            _validate_action(action)
            if action[STATUS] == CONFIRMED_SKILL and (key in SELF_ACTIONS or action[EFFECT] in SELF_ACTIONS):
                if key != action[EFFECT] or action[MINIMUM_RANGE] or action[MAXIMUM_RANGE]:
                    raise ValueError("자기 대상 액션의 효과와 사거리를 확인하세요.")
        except ValueError as error:
            raise ValueError(f"스킬 동작 {key} 오류. {error}") from error
