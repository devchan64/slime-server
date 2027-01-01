"""조우 후보의 자격과 거리 정책. 호출자가 채널 잠금과 예약·전투 저장을 담당한다."""

from slime_engine.field_encounter import nearest_aggressor, within_field_range

from . import game_states
from .battle_footprint import ID, POSITION

MONSTERS = "monsters"
STATE = "state"
FIELD_SLOTS = "slots"
INSTANCE_ID = "monsterInstanceId"
DISPOSITION = "disposition"
GROUP = "group"
AGGRO_RANGE = "aggroRange"
DEFAULT_AGGRO_RANGE = 2
ENGAGE_RANGE = 1
PARTY_MEMBER_RANGE = 3


def find_monster(world: dict, monster_id: str) -> dict | None:
    return next((unit for unit in world[MONSTERS] if unit[ID] == monster_id), None)


def can_engage(monster: dict | None, field: dict) -> bool:
    """직접 조우와 파티 예약은 현재 맵의 살아 있는 배치 개체만 허용한다."""
    return bool(
        monster and monster[STATE] == game_states.MONSTER_AVAILABLE
        and monster[ID] in field[FIELD_SLOTS] and monster.get(INSTANCE_ID)
    )


def in_engage_range(player_data: dict, monster: dict) -> bool:
    return within_field_range(player_data[POSITION], monster[POSITION], ENGAGE_RANGE)


def aggressive_monster(player_data: dict, slots: dict, world: dict, *, radius_bonus: int = 0) -> dict | None:
    """선공 가능한 개체만 비교한다. 이전 배치에 선공 반경이 없으면 두 칸을 적용한다."""
    candidates = []
    for monster in world[MONSTERS]:
        slot = slots.get(monster[ID])
        if (
            not slot
            or monster[STATE] != game_states.MONSTER_AVAILABLE
            or monster[DISPOSITION] != game_states.MONSTER_AGGRESSIVE
            or not monster.get(INSTANCE_ID)
        ):
            continue
        radius = slot[GROUP].get(AGGRO_RANGE, DEFAULT_AGGRO_RANGE)
        candidates.append((monster, radius + radius_bonus))
    if not candidates:
        return None
    return nearest_aggressor(player_data[POSITION], candidates)
