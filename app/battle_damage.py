"""전투별 비공개 상태로 피해를 재현한다. 미리보기와 AI는 난수를 소비하지 않는다."""
from collections.abc import Callable
from secrets import token_hex
from slime_engine.simulation import damage_roll, movement_roll

from app.domain import habitat_skills, common_actions

DAMAGE_RANDOM = "damageRandom"
SEED = "seed"
COUNTER = "counter"


def initialize_damage_random(current_battle_state):
    current_battle_state[DAMAGE_RANDOM] = dict(seed=token_hex(32), counter=0)


def roll_attack_damage(current_battle_state, maximum_hit_damage):
    """난수 상태가 없는 이전 전투는 최대 피해를 그대로 적용한다."""
    if maximum_hit_damage == 0:
        return 0
    if current_battle_state is None or DAMAGE_RANDOM not in current_battle_state:
        return maximum_hit_damage
    state = current_battle_state[DAMAGE_RANDOM]
    seed, counter = state[SEED], state[COUNTER]
    state[COUNTER] += 1
    return damage_roll(seed, counter, maximum_hit_damage)


def physical_damage(battle: dict, source: dict, target: dict, maximum: int,
                    roll_damage: Callable[[dict, int], int], *, melee: bool = False) -> int:
    """진흙은 시도 시, 엄폐는 명중 시 소모한다. 명중 추첨도 전투 저장 순번을 사용한다."""
    if source.pop(habitat_skills.MUDDY, False):
        state = battle.get(DAMAGE_RANDOM)
        if state is not None:
            roll, state[COUNTER] = movement_roll(
                state[SEED], state[COUNTER], habitat_skills.MISS_DENOMINATOR,
            )
            if roll == 0:
                return 0
    # 빗나간 공격은 웅크리기를 소모하지 않는다. 감소 후 피해가 0인 명중은 소모한다.
    if melee:
        target.pop(common_actions.CROUCHING, None)
    damage = roll_damage(battle, maximum)
    if damage and target.pop(habitat_skills.HIDDEN, False):
        return (damage + habitat_skills.COVER_DIVISOR - 1) // habitat_skills.COVER_DIVISOR
    return damage
