"""품목의 제작 당시 분류와 캐릭터가 선택하는 장착 위치를 구분한다."""

from .battle_stats import BODY, MAIN_HAND

LOADOUT = "equipmentLoadout"
ACCESSORY_SLOTS = ("accessory_1", "accessory_2", "accessory_3", "accessory_4")
LOADOUT_SLOTS = (MAIN_HAND, BODY, *ACCESSORY_SLOTS)
TOOL = "tool"
ACCESSORY_TYPES = ("back", "feet", TOOL, "accessory")
ITEM_SLOT = "slot"
REQUIRED_TOOL = "requiredToolId"


def compatible_slots(item_slot: str) -> tuple[str, ...]:
    """이전 망토·장화·도구 사본도 그대로 장착한다. 폐기된 보조 손은 허용하지 않는다."""
    if item_slot in ACCESSORY_TYPES:
        return ACCESSORY_SLOTS
    return (item_slot,) if item_slot in (MAIN_HAND, BODY) else ()
