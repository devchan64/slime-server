"""행동 선택·실행·미리보기가 공유하는 전투 행동력 계약."""

from slime_engine.targeting import AP_COST as AP_COST
from slime_engine.terrain_costs import AP as AP

ACTION_POINTS = "actionPoints"
BASIC_ATTACK_AP_COST = "basicAttackApCost"
ATTACK_COST = 3
LEGACY_ATTACK_COST = 3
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


def _positive_cost(cost: int) -> int:
    if type(cost) is not int or cost < 1:
        raise ValueError("행동 비용은 양의 정수 AP여야 합니다.")
    return cost


def battle_action_costs(catalog: dict) -> dict:
    """전투 생성 시 비용을 복사해 이후 원장 변경이 진행 중인 전투에 영향을 주지 않게 한다."""
    rules = catalog.get(ACTION_POINTS, {})
    return {
        BASIC_ATTACK_AP_COST: _positive_cost(rules.get(BASIC_ATTACK_AP_COST, ATTACK_COST)),
        GUARD_AP_COST: _positive_cost(rules.get(GUARD_AP_COST, GUARD_COST)),
    }


def basic_attack_cost(battle: dict) -> int:
    return _positive_cost(battle.get(BASIC_ATTACK_AP_COST, LEGACY_ATTACK_COST))


def guard_cost(battle: dict) -> int:
    return _positive_cost(battle.get(GUARD_AP_COST, LEGACY_GUARD_COST))
