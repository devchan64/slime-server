"""방어력 및 방어 태세를 적용해 한 번의 명중 피해를 계산한다."""


def resolve_hit_damage(attack, defense, guarding, *, minimum_damage, guard_divisor):
    damage = max(minimum_damage, attack - defense)
    return max(minimum_damage, damage // guard_divisor) if guarding else damage
