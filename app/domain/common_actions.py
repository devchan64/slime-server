"""행동 주체와 무관하게 같은 슬롯·비용·대상 규칙을 적용한다."""
from slime_engine.costs import BASIS_POINTS
from slime_engine.geometry import grid_distance, point
from .battle_footprint import POSITION

MOVE_RESULT = "movement"
BODY_CHECK = "body_check"
MINIMUM_ATTACK_BONUS = "minimumAttackBonus"
BODY_CHECK_BONUS = 1
CHARGE = "short_charge"
CROUCH = "crouch"
RETREAT = "retreat"
SELF_ACTIONS = (CROUCH, RETREAT)
USED = "usedCommonActions"
CROUCHING = "crouching"


def attack_modifiers(action_id: str) -> dict[str, int]:
    """편성 안내와 새 전투 사본은 같은 공격 보정치를 사용한다."""
    if action_id == BODY_CHECK:
        return {MINIMUM_ATTACK_BONUS: BODY_CHECK_BONUS}
    return {}


def retreat_cell(actor: dict, enemies: list[dict], cells: list[dict]) -> dict | None:
    """가장 가까운 적과 거리가 늘어날 때만 이동한다. 동률은 기존 인접 칸 순서다."""
    if not enemies or not cells:
        return None

    def nearest(cell):
        return min(grid_distance(cell, enemy[POSITION]) for enemy in enemies)

    if nearest(actor[POSITION]) != 1:
        return None
    best = max(cells, key=nearest)
    return best if nearest(best) > 1 else None


def charge_cell(actor: dict, target: dict, cells: list[dict]) -> dict | None:
    """직선 두 칸 사이에 있는 유일한 인접 칸을 찾는다."""
    if grid_distance(actor[POSITION], target[POSITION]) != 2:
        return None
    start, end = point(actor[POSITION]), point(target[POSITION])
    if not any(a == b for a, b in zip(start, end)):
        return None
    return next((cell for cell in cells if grid_distance(cell, target[POSITION]) == 1), None)


def melee_limit(target: dict, maximum: int, guard: int | bool, *, counter: bool = False) -> int:
    """기존 방어가 적용된 피해에 더 강한 감소분만 반영한다. 반격의 70% 감소가 우선한다."""
    reduction = target.get(CROUCHING)
    if not reduction or counter or guard is True or guard >= reduction:
        return maximum
    return maximum * (BASIS_POINTS - reduction) // (BASIS_POINTS - guard)
