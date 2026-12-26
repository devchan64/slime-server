"""호위 연결의 저장과 해제는 서버가 담당한다."""

from slime_engine.targeting import PROTECTED_BY_ID, PROTECTING_ID, guard_adjacent, intercepting_guard

from app.domain.battle_footprint import BATTLEFIELD, ID, UNITS
from app.domain.battle_skills import PROTECT as PROTECT, RALLY as RALLY, SWAP as SWAP
from app.domain.battle_stats import HP
from app import story_duel

INTERCEPT_DEFENSE_MULTIPLIER = 2


def adjacent(battle: dict, actor: dict, target: dict) -> bool:
    return guard_adjacent(actor, target, battle[BATTLEFIELD])


def hit_target(battle: dict, target: dict) -> tuple[dict, int]:
    """원래 대상의 사거리 판정 후 실제 피격자와 방어력 배율을 반환한다."""
    if story_duel.protected(battle, target):
        return target, story_duel.WARD_DEFENSE
    if not target.get(PROTECTED_BY_ID):
        return target, 1
    guard = intercepting_guard(battle[UNITS], target, battle[BATTLEFIELD])
    if guard is None:
        return target, 1
    return guard, INTERCEPT_DEFENSE_MULTIPLIER


def release_broken_links(battle: dict) -> None:
    """사망·이탈한 호위 연결만 해제한다. 보호 대상이 다른 호위자를 가리키면 그 연결은 보존한다."""
    units = battle[UNITS]
    for guard in units:
        ward_id = guard.get(PROTECTING_ID)
        if not ward_id:
            continue
        ward = next((unit for unit in units if unit[ID] == ward_id), None)
        if ward and guard[HP] and ward[HP] and adjacent(battle, guard, ward):
            continue
        guard.pop(PROTECTING_ID)
        if ward and ward.get(PROTECTED_BY_ID) == guard[ID]:
            ward.pop(PROTECTED_BY_ID)
