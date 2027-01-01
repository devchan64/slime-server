"""첫 유효 타격에만 적용되는 공통 강화·약화 상태."""
from slime_engine.costs import BASIS_POINTS

BARRIER = "magicBarrier"
WEAKNESS = "magicWeakness"
EFFECTS = (BARRIER, WEAKNESS)
SKILLS = {BARRIER: "enhancement_magic", WEAKNESS: "weakening_magic"}
SELF_CAST = "newSelfBarrier"
USED = "usedSupportSpells"
SUPPORT_MOTION = "support"


def cast(actor: dict, target: dict, effect: str, power: int) -> None:
    """위력 100%당 피해 1점. 자신에게 걸면 시전 중인 차례는 세지 않는다."""
    target[effect] = power // BASIS_POINTS
    if actor is target:
        target[SELF_CAST] = True


def end_turn(unit: dict) -> None:
    """다른 유닛의 행동이나 같은 차례의 추가 명령에는 만료시키지 않는다."""
    unit.pop(WEAKNESS, None)
    if not unit.pop(SELF_CAST, False):
        unit.pop(BARRIER, None)


def reduced_damage(source: dict, target: dict, damage: int, *, consume: bool = False) -> int:
    """미리보기는 상태를 유지한다. 약화로 전부 막힌 경우 보호막도 유지한다."""
    for unit, effect in ((source, WEAKNESS), (target, BARRIER)):
        if damage > 0 and effect in unit:
            damage = max(0, damage - unit[effect])
            if consume:
                del unit[effect]
    return damage
