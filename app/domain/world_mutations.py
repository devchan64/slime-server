"""개체의 변이는 생성 때 정한다. 소모 상태는 전투 유닛에만 기록한다."""
from slime_engine.health import HP_SCALE
from app.domain.battle_footprint import UNITS
from app.domain.battle_stats import HP, MAX_HP, exact_hp, heal

TRAIT = "worldMutation"
HARDEN = "harden"
ELASTIC = "elastic"
ABSORB = "absorb"
SPENT = "hardeningSpent"
ABSORB_TURN = "absorbTurn"
TRIGGERED = "mutationTriggered"


def choose(roll: int, *, movable: bool, can_absorb: bool):
    """조건에 맞지 않는 구간은 재추첨하지 않는다."""
    if not 0 <= roll < 100:
        raise ValueError("변이 추첨 범위를 확인하세요.")
    if 88 <= roll < 93:
        return HARDEN
    if 93 <= roll < 97 and movable:
        return ELASTIC
    if roll >= 97 and can_absorb:
        return ABSORB
    return None


def hardened_damage(target, damage):
    """직접 피해의 양 끝값을 미리 볼 때는 경화를 소모하지 않는다."""
    if target.get(TRAIT) != HARDEN or target.get(SPENT) or damage < 2:
        return damage
    return damage - max(1, damage * 3 // 10)


def direct_damage(target, damage):
    adjusted = hardened_damage(target, damage)
    if damage > 0 and target.get(TRAIT) == HARDEN and not target.get(SPENT):
        target.update(hardeningSpent=True, mutationTriggered=True)
    return adjusted


def push_steps(target, steps):
    if steps > 0 and target.get(TRAIT) == ELASTIC:
        target[TRIGGERED] = True
        return steps - 1
    return steps


def absorb(actor, turn, loss_units):
    """첫 기본 공격이 빗나가도 기회는 소진한다. 실제 HP 손실량만 회복 근거로 쓴다."""
    if actor.get(TRAIT) != ABSORB or actor.get(ABSORB_TURN) == turn:
        return
    actor[ABSORB_TURN] = turn
    if actor[HP] <= 0:
        return
    amount = min(max(0, loss_units) // (4 * HP_SCALE), actor[MAX_HP] // 10)
    before = exact_hp(actor)
    if amount:
        heal(actor, amount * HP_SCALE)
        if exact_hp(actor) > before:
            actor[TRIGGERED] = True


METRICS = "mutationMetricsV1"
GENERATED = "generated"
MUTATED = "mutated"
BATTLES = "battles"
ACTIVATIONS = "activations"
COUNTED = "mutationBattleCounted"


def count_spawn(world, monster):
    """채널 잠금 아래 새 생성 식별자에 대한 판정 직후 한 번만 집계한다."""
    metrics = world.setdefault(METRICS, {})
    metrics[GENERATED] = metrics.get(GENERATED, 0) + 1
    if monster.get(TRAIT):
        metrics[MUTATED] = metrics.get(MUTATED, 0) + 1


def count_battle(world, battle):
    """참가 인원과 발동 횟수에 관계없이 정산된 변이 전투 한 건으로 집계한다."""
    if battle.get(COUNTED):
        return
    participants = [unit for unit in battle[UNITS] if unit.get(TRAIT)]
    if not participants:
        return
    metrics = world.setdefault(METRICS, {})
    metrics[BATTLES] = metrics.get(BATTLES, 0) + 1
    if any(unit.get(TRIGGERED) for unit in participants):
        metrics[ACTIVATIONS] = metrics.get(ACTIVATIONS, 0) + 1
    battle[COUNTED] = True
