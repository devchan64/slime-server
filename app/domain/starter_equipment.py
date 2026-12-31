"""월드 설정과 장비 지급 양쪽에서 카탈로그를 불러오지 않고 지급 정의를 검사한다."""
from app.domain.battle_stats import CATEGORY, MAIN_HAND
from app.domain.equipment_slots import ITEM_SLOT
from app.domain.player import VERSION

LEDGER_DATA = "data"
WORLD_STARTER = "worldStarterEquipment"
EQUIPMENT_INDEX = "equipment/index.yaml"
TRACE_STARTER = "traceStarterEquipment"
STAFF = "training-staff"
KIND = "staff"
DURABILITY = "maxDurability"
BONUS = "statBonus"
CRAFT = "craft"
PRICE = "referencePriceP"
REQUIRED_TEXT_FIELDS = ("name", "englishName", "description")
POSITIVE_INTEGER_FIELDS = (VERSION, "weightG", DURABILITY)
BONUS_FIELDS = ("attackFlat", "defenseFlat")


def checked_staff(rules: dict) -> dict:
    """등록 검사와 실제 지급이 같은 기준을 사용한다. 잘못된 항목은 검수자에게만 알린다."""
    group = rules.get(WORLD_STARTER)
    spec = group.get(STAFF) if isinstance(group, dict) else None
    if not isinstance(spec, dict):
        raise ValueError(f"{WORLD_STARTER}.{STAFF} 지급 정의가 없습니다.")
    if STAFF in rules[CRAFT] or STAFF in rules.get(TRACE_STARTER, {}):
        raise ValueError("지급 장비 ID가 제작품 또는 스토리 장비와 중복됩니다.")
    if spec.get(ITEM_SLOT) != MAIN_HAND or spec.get(CATEGORY) != KIND:
        raise ValueError("주무기 슬롯과 스태프 분류를 확인하세요.")
    if type(spec.get(PRICE)) is not int or spec[PRICE] != 0:
        raise ValueError(f"{PRICE} 값은 정수 0이어야 합니다.")
    for key in REQUIRED_TEXT_FIELDS:
        if not isinstance(spec.get(key), str) or not spec[key].strip():
            raise ValueError(f"{key} 문구가 필요합니다.")
    for key in POSITIVE_INTEGER_FIELDS:
        if type(spec.get(key)) is not int or spec[key] <= 0:
            raise ValueError(f"{key} 값은 양의 정수여야 합니다.")
    bonus = spec.get(BONUS)
    if not isinstance(bonus, dict) or not all(type(bonus.get(k)) is int for k in BONUS_FIELDS):
        raise ValueError(f"{BONUS} 공격과 방어 보정값은 정수여야 합니다.")
    return spec
