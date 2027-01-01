"""장착과 내구도, 스킬 숙련도를 반영한 공격·방어력."""

from slime_engine.costs import scale_amount

from app.domain.battle_stats import (
    BODY, LONGSWORD as LONGSWORD, MAIN_HAND, support_percent,
    CATEGORY as CATEGORY, DURABILITY as DURABILITY, SLOTS as SLOTS,
    PHYSICAL_ACTIVITY as PHYSICAL_ACTIVITY, LONGSWORD_TECHNIQUE as LONGSWORD_TECHNIQUE,
)
from app.domain.player_precision import ATTRIBUTE_POINT_FRACTION_SCALE, read_attribute_hundredths

from app.domain.equipment_slots import LOADOUT as LOADOUT
SKILLS = "skills"
ATTACK_BONUS = "attackFlat"
DEFENSE_BONUS = "defenseFlat"


def player_stats(data: dict) -> tuple[int, int]:
    """신체 0.01점에 숙련도 백분율을 적용해 정수로 내린 뒤 장비 보너스를 더한다."""
    body = read_attribute_hundredths(data, BODY)
    slots = data.get(LOADOUT, {}).get(SLOTS, {})
    equipped = {slot: item for slot, item in slots.items() if item and item.get(DURABILITY, 0) > 0}
    weapon = equipped.get(MAIN_HAND, {})
    skills = data.get(SKILLS, {})
    support = skills.get(PHYSICAL_ACTIVITY, 0)
    if weapon.get(CATEGORY) == LONGSWORD:
        support = max(support, skills.get(LONGSWORD_TECHNIQUE, 0))
    attack = scale_amount(1000 + 2 * body, support_percent(support)) + weapon.get(ATTACK_BONUS, 0)
    defense = body // ATTRIBUTE_POINT_FRACTION_SCALE + sum(item.get(DEFENSE_BONUS, 0) for item in equipped.values())
    return attack, defense
