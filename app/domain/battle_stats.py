"""전투 시작 능력치와 스킬 적용량. 전투 HP는 올림한 정수에서 오프셋을 뺀 값이다."""

from collections.abc import Callable
from fractions import Fraction

from slime_engine.combat import resolve_hit_damage
from slime_engine.costs import BASIS_POINTS, scale_amount
from slime_engine.health import HP_SCALE, battle_health, effective_recovery, exact_health, health_ratio as exact_health_ratio

WEAR_POLICY = "equipmentWearPolicy"
WEAR_CHANCE = "chanceBasisPoints"
WEAR_LOSS = "loss"
SLOTS = "slots"
DURABILITY = "currentDurability"
PHYSICAL_ACTIVITY = "physical_activity"
CATEGORY = "category"
LONGSWORD_TECHNIQUE = "longsword_technique"
MAIN_HAND = "main_hand"
EQUIPMENT = "equipment"
REQUIRED_EQUIPMENT = "requiredEquipment"
LONGSWORD = "longsword"
BASIC_ATTACK_AVAILABLE = "basicAttackAvailable"
ATTACK_VALUE = "attack"
DEFENSE_VALUE = "defense"
GUARDING = "guard"
MINIMUM_DAMAGE = 1
GUARD_DIVISOR = 2
BODY = "body"
SUPPORT_LEVEL = "supportLevel"
ATTACK_PERCENT = "attackPercent"
HP = "hp"
MAX_HP = "maxHp"
HP_OFFSET = "hpOffset"
SPIRIT = "spiritHundredths"
POWER = "powerBasisPoints"
DRAIN = "drainBasisPoints"
HEALING = "healing"


def support_percent(level: int) -> int:
    return 100 + 5 * level


def monster_attack(body: int, level: int, attack_percent: int) -> int:
    """두 백분율을 모두 곱한 다음 한 번만 내린다. 무기 보너스는 호출자가 더한다."""
    return max(1, scale_amount(10 + 2 * body, support_percent(level) * attack_percent))


def roll_weapon_wear(policy: dict, draw: Callable[[int], int]) -> bool:
    """사용 가능한 무기에만 호출한다. 확률이 0%나 100%여도 난수를 한 번 소비한다."""
    return draw(BASIS_POINTS) < policy[WEAR_CHANCE]


def hit_damage(
    attack: int, defense: int, guarding: bool | int, *,
    defense_multiplier: int = 1, defense_basis_points: int = BASIS_POINTS,
    attack_units_per_point: int = 1, attack_basis_points: int = BASIS_POINTS,
) -> int:
    """필드 전투의 최소 피해와 방어 태세를 적용한 추첨 전 상한을 반환한다."""
    return resolve_hit_damage(
        attack, defense, guarding is True, minimum_damage=MINIMUM_DAMAGE, guard_divisor=GUARD_DIVISOR,
        guard_reduction_basis_points=guarding if type(guarding) is int else None,
        defense_multiplier=defense_multiplier, defense_basis_points=defense_basis_points,
        attack_units_per_point=attack_units_per_point, attack_basis_points=attack_basis_points,
    )


def exact_hp(unit: dict) -> int:
    """이전 전투의 오프셋 없는 HP는 정수로 해석한다."""
    return exact_health(unit[HP], unit.get(HP_OFFSET, 0))


def health_ratio(unit: dict) -> Fraction:
    """전투의 남은 체력 비율을 표시 HP로 반올림하지 않고 비교한다."""
    return exact_health_ratio(exact_hp(unit), unit[MAX_HP])


def heal(unit: dict, amount: int) -> None:
    """0.01 HP 단위로 반영한다. 피해는 호출자가 현재 체력 이내의 음수로 제한한다."""
    current = exact_hp(unit)
    if amount < 0:
        remaining = min(unit[MAX_HP] * HP_SCALE, current + amount)
    else:
        remaining = current + effective_recovery(current, unit[MAX_HP], amount)
    health = battle_health(remaining)
    unit.update(hp=health.displayed, hpOffset=health.offset)


def healing_power(actor: dict, action: dict) -> int:
    """화면에는 대상의 남은 회복 여유와 무관하게 스킬 자체의 회복량을 표시한다."""
    return scale_amount(actor[SPIRIT], action[POWER])


def effective_healing(actor: dict, action: dict, target: dict) -> int:
    """AI는 최대 HP를 초과하는 양을 제외해 회복 대상을 비교한다."""
    return effective_recovery(exact_hp(target), target[MAX_HP], healing_power(actor, action))
