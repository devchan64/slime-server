"""자동 전투의 후보 비교 순서. 같은 키는 지정된 동점 기준이나 입력 순서로 결정한다."""

from fractions import Fraction

from slime_engine.escort import GuardRoute, Interception, ThreatenedAlly
from slime_engine.targeting import AttackOption, RecoveryChoice, SkillTarget

from .action_points import AP_COST
from .battle_footprint import ID


def basic_target(_target: dict, in_range: bool, steps: int) -> tuple[bool, int]:
    """사거리 안의 적을 우선한다. 동점이면 플레이어만 ID로 정렬한다."""
    return not in_range, steps


def monster_attack(option: AttackOption, exceeds_hp: bool) -> tuple[bool, int, int, str]:
    """실제 피격자의 체력 이하에서 피해를 최대화한다. 모두 초과하면 비용과 행동 ID로 고른다."""
    damage_order = 0 if exceeds_hp else -option.damage
    return exceeds_hp, damage_order, option.ap_cost, option.action_id


def recovery(choice: RecoveryChoice, restored: int) -> tuple[int, int, str, str]:
    """초과분을 제외한 회복량이 같을 때만 AP를 절약한다."""
    action_id, skill, target = choice
    return -restored, skill[AP_COST], target[ID], action_id


def skill_target(candidate: SkillTarget) -> tuple[Fraction | int, int, str]:
    """아군은 체력 비율이 낮은 순서다. 적은 같은 우선순위로 들어와 거리부터 비교한다."""
    return candidate.priority, candidate.steps, candidate.unit[ID]


def escort_priority(candidate: ThreatenedAlly) -> tuple[Fraction, int]:
    """체력 비율이 낮은 아군부터 보호하고 동률이면 공격 가능한 적이 많은 쪽을 택한다."""
    return candidate.health_ratio, -candidate.threats


def guard_route(route: GuardRoute) -> tuple[int, int, int]:
    """보호·방어 비용을 확보한 경로 중 위협이 적은 도착 칸을 우선한다."""
    return route.threats, route.cost, len(route.path)


def interception(candidate: Interception) -> tuple[bool, int, str]:
    """대형에 들어온 적을 먼저 저지하고 같은 조건이면 접근 비용과 대상 ID로 고른다."""
    return candidate.early, candidate.cost, candidate.priority
