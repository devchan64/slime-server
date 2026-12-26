"""진영별 시작 칸을 중복 없이 추첨한다."""

from copy import deepcopy
from random import SystemRandom

from .geometry import point

BATTLE_POSITION_RANDOMIZER = SystemRandom()
SPAWNS = {"ally": "allySpawns", "enemy": "enemySpawns"}


def select_battle_positions(current_field_definition, current_ally_count, current_enemy_count):
    """아군부터 추첨하며 후보 목록을 변경하지 않는다. 진영 간 중복도 오류다."""
    selected = {}
    occupied = set()
    for (side, key), count in zip(SPAWNS.items(), (current_ally_count, current_enemy_count)):
        candidates = current_field_definition[key]
        if type(count) is not int or count < 1:
            raise ValueError(f"전투 참가 수는 양의 정수여야 합니다: {side}")
        if count > len(candidates):
            raise ValueError(f"전투 참가 수가 시작 가능 타일 수를 초과합니다: {side}")
        cells = {point(candidate) for candidate in candidates}
        if len(cells) != len(candidates):
            raise ValueError(f"시작 가능 타일에 중복이 있습니다: {side}")
        selected[side] = deepcopy(BATTLE_POSITION_RANDOMIZER.sample(candidates, count))
        if cells & occupied:
            raise ValueError("양 진영의 시작 가능 타일이 겹칩니다.")
        occupied.update(cells)
    return selected
