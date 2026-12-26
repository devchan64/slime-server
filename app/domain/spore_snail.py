"""독갓달팽이의 포자 예고와 중독은 전투 개체에만 저장한다."""
from slime_engine.geometry import grid_distance

from .battle_footprint import APPEARANCE, ID, POSITION
from .battle_stats import HP

SPECIES = "spore-snail"
PHASE = "sporePhase"
WAITING_FOR = "sporeAttackerId"
WARNING = "warning"
READY = "ready"
SPENT = "spent"
POISON = "sporePoisonActions"
RADIUS = 1
DURATION = 2
DAMAGE = 2


def warn_on_hit(snail: dict, attacker: dict, damage: int) -> None:
    """피해를 준 행동의 종료 처리 뒤 호출해 그 행동을 회피 기회로 세지 않는다."""
    if snail.get(APPEARANCE) != SPECIES or PHASE in snail:
        return
    if damage > 0 and snail[HP] > 0:
        snail[PHASE] = WARNING
        snail[WAITING_FOR] = attacker[ID]


def finish_action(actor: dict, opponents: list[dict]) -> int:
    """행동자에게 남은 중독을 한 번 적용하고 이 행동자를 기다리던 예고를 해제한다."""
    damage = 0
    if actor.get(POISON, 0) > 0:
        damage = min(actor[HP], DAMAGE)
        actor[HP] -= damage
        actor[POISON] -= 1
        if not actor[POISON] or not actor[HP]:
            del actor[POISON]
    for snail in opponents:
        if snail.get(PHASE) == WARNING and snail[WAITING_FOR] == actor[ID]:
            del snail[WAITING_FOR]
            snail[PHASE] = READY
    return damage


def release_spores(snail: dict, opponents: list[dict]) -> bool:
    """피격 직후 공격자가 물러났더라도 방출은 행동을 소모한다."""
    if snail.get(PHASE) != READY or not snail[HP]:
        return False
    for target in opponents:
        if target[HP] and grid_distance(snail[POSITION], target[POSITION]) <= RADIUS:
            target[POISON] = DURATION
    snail[PHASE] = SPENT
    return True


def consume_turn(snail: dict, opponents: list[dict]) -> bool:
    """예고 중에는 이동과 공격을 쉬고, 공격자가 쓰러지거나 이탈하면 기다리지 않는다."""
    if snail.get(PHASE) == WARNING:
        attacker = snail[WAITING_FOR]
        if any(unit[HP] and unit[ID] == attacker for unit in opponents):
            return True
        del snail[WAITING_FOR]
        snail[PHASE] = READY
    return release_spores(snail, opponents)
