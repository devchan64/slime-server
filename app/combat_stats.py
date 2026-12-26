"""장착과 내구도, 스킬 숙련도를 반영한 공격·방어력."""

from app.domain.player_precision import read_attribute_hundredths


def player_stats(data):
    body = read_attribute_hundredths(data, "body")
    slots = data.get("equipmentLoadout", {}).get("slots", {})
    equipped = {k: v for k, v in slots.items() if v and v.get("currentDurability", 0) > 0}
    weapon = equipped.get("main_hand", {})
    skills = data.get("skills", {})
    support = skills.get("physical_activity", 0)
    if weapon.get("category") == "longsword":
        support = max(support, skills.get("longsword_technique", 0))
    attack = (1000 + 2 * body) * (100 + 5 * support) // 10000 + weapon.get("attackFlat", 0)
    defense = body // 100 + sum(v.get("defenseFlat", 0) for v in equipped.values())
    return attack, defense
