"""행동 선택·실행·미리보기가 공유하는 전투 행동력 계약."""

from slime_engine.costs import BASIS_POINTS, recover_action_points
from slime_engine.targeting import AP_COST as AP_COST
from slime_engine.terrain_costs import AP as AP

ACTION_POINTS = "actionPoints"
ACTION_POINTS_DOCUMENT = "config.equipment.action-points"
GRAMS_PER_AP = "weightGramsPerAp"
AP_PER_ATTRIBUTE_POINT = "apPerAttributePoint"
MINIMUM_EFFECTIVE_AP = "minimumEffectiveAp"
WEIGHT_RULES = {
    "rounding": "floor_total_weight",
    "scope": "equipped_unique_instances",
}
BASIC_ATTACK_AP_COST = "basicAttackApCost"
ATTACK_COST = 3
LEGACY_ATTACK_COST = 3
GUARD_AP_COST = "guardApCost"
GUARD_COST = 1
LEGACY_GUARD_COST = 1
MAX_AP = "maxAp"
AP_AFTER = "apAfter"
RECOVERY_POLICY = "apRecoveryPolicyVersion"
RESET_BALANCE_POLICY = 1
CARRY_OVER_POLICY = 2
CARRY_OVER_AP = "carryOverAp"
RECOVERY_BASIS_POINTS = "recoveryBasisPoints"
DEFAULT_RECOVERY_RATE = 5000
LEGACY_CARRY_RATE = 5000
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


def battle_recovery_settings(catalog: dict) -> dict:
    """이월 여부는 기존 클라이언트가 읽는 정책 번호로, 회복률은 별도 값으로 저장한다."""
    rules = catalog.get(ACTION_POINTS, {})
    carry = rules.get(CARRY_OVER_AP, True)
    rate = rules.get(RECOVERY_BASIS_POINTS, DEFAULT_RECOVERY_RATE)
    if type(carry) is not bool or type(rate) is not int or not 0 <= rate <= BASIS_POINTS:
        raise ValueError("행동력 이월 여부와 회복률을 확인하세요.")
    return {
        RECOVERY_POLICY: CARRY_OVER_POLICY if carry else RESET_BALANCE_POLICY,
        RECOVERY_BASIS_POINTS: rate,
    }


def validate_action_point_rules(rules: dict) -> None:
    """편집 후보와 배포본에서 전투를 만들기 전에 지원하는 계산 방식과 입력 범위를 확인한다."""
    if not isinstance(rules, dict):
        raise ValueError("행동력 설정은 객체여야 합니다.")
    weight = rules.get(GRAMS_PER_AP)
    if type(weight) is not int or weight <= 0:
        raise ValueError(f"{GRAMS_PER_AP} 값은 양의 정수여야 합니다.")
    for field in (AP_PER_ATTRIBUTE_POINT, MINIMUM_EFFECTIVE_AP):
        if field in rules and (type(rules[field]) is not int or rules[field] < 0):
            raise ValueError(f"{field} 값은 0 이상의 정수여야 합니다.")
    for field, supported in WEIGHT_RULES.items():
        if field in rules and rules[field] != supported:
            raise ValueError(f"지원하지 않는 장비 중량 계산 방식입니다. {field}에는 {supported}를 사용하세요.")
    catalog = {ACTION_POINTS: rules}
    battle_action_costs(catalog)
    battle_recovery_settings(catalog)


def next_turn_ap(unit: dict, battle: dict | None = None) -> int:
    """조회만으로 페널티를 소모하지 않는다. 미등록 버전은 이전 전투처럼 전량 회복한다."""
    saved = battle or {}
    policy = saved.get(RECOVERY_POLICY)
    carry = policy == CARRY_OVER_POLICY
    rate = BASIS_POINTS
    if policy in (RESET_BALANCE_POLICY, CARRY_OVER_POLICY):
        rate = saved.get(RECOVERY_BASIS_POINTS, LEGACY_CARRY_RATE if carry else BASIS_POINTS)
    return recover_action_points(
        unit[AP] if carry else 0, unit[MAX_AP], unit.get(RECOVERY_PENALTY, 0),
        recovery_basis_points=rate, carry_over=carry,
    )


def future_ap_limit(unit: dict, battle: dict) -> int | None:
    """일회성 페널티가 끝난 뒤 확보할 수 있는 잔액이다. 최대치 없는 구 전투는 제한하지 않는다."""
    if MAX_AP not in unit:
        return None
    maximum = unit[MAX_AP]
    gain = next_turn_ap({AP: 0, MAX_AP: maximum}, battle)
    if battle.get(RECOVERY_POLICY) == CARRY_OVER_POLICY and gain > 0:
        return maximum
    return gain


def can_accumulate_ap(unit: dict, battle: dict, cost: int) -> bool:
    """현재 또는 이후 턴에 공격 비용을 낼 수 있는지 확인한다."""
    if unit.get(AP, 0) >= cost:
        return True
    limit = future_ap_limit(unit, battle)
    return limit is None or limit >= cost


def basic_attack_cost(battle: dict) -> int:
    return _positive_cost(battle.get(BASIC_ATTACK_AP_COST, LEGACY_ATTACK_COST))


def guard_cost(battle: dict) -> int:
    return _positive_cost(battle.get(GUARD_AP_COST, LEGACY_GUARD_COST))
