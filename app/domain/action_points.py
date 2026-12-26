"""행동 선택·실행·미리보기가 공유하는 전투 행동력 계약."""

from slime_engine.targeting import AP_COST as AP_COST
from slime_engine.terrain_costs import AP as AP

ATTACK_COST = 3
GUARD_AP_COST = "guardApCost"
GUARD_COST = 1
LEGACY_GUARD_COST = 1
MAX_AP = "maxAp"
AP_AFTER = "apAfter"
RECOVERY_POLICY = "apRecoveryPolicyVersion"
RECOVERY_PENALTY = "nextTurnApRecoveryPenalty"
MINIMUM_AP_COST = "minimumApCost"
MAXIMUM_AP_COST = "maximumApCost"
EXPECTED_AP_COST = "expectedApCost"


def guard_cost(battle: dict) -> int:
    """전투 생성 시 저장한 방어 비용을 읽는다. 비용 필드가 없는 이전 AP 전투는 1을 유지한다."""
    cost = battle.get(GUARD_AP_COST, LEGACY_GUARD_COST)
    if type(cost) is not int or cost < 1:
        raise ValueError("방어 비용은 양의 정수 AP여야 합니다.")
    return cost
