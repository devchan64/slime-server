"""행동 선택·실행·미리보기가 공유하는 전투 행동력 계약."""

from slime_engine.targeting import AP_COST as AP_COST
from slime_engine.terrain_costs import AP as AP

ATTACK_COST = 3
MAX_AP = "maxAp"
RECOVERY_POLICY = "apRecoveryPolicyVersion"
RECOVERY_PENALTY = "nextTurnApRecoveryPenalty"
MINIMUM_AP_COST = "minimumApCost"
MAXIMUM_AP_COST = "maximumApCost"
EXPECTED_AP_COST = "expectedApCost"
