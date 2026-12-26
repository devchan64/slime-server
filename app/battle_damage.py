"""전투별 비공개 상태로 피해를 재현한다. 미리보기와 AI는 난수를 소비하지 않는다."""
from secrets import token_hex
from slime_engine.simulation import damage_roll

DAMAGE_RANDOM = "damageRandom"
SEED = "seed"
COUNTER = "counter"


def initialize_damage_random(current_battle_state):
    current_battle_state[DAMAGE_RANDOM] = dict(seed=token_hex(32), counter=0)


def roll_attack_damage(current_battle_state, maximum_hit_damage):
    """난수 상태가 없는 이전 전투는 최대 피해를 그대로 적용한다."""
    if current_battle_state is None or DAMAGE_RANDOM not in current_battle_state:
        return maximum_hit_damage
    state = current_battle_state[DAMAGE_RANDOM]
    seed, counter = state[SEED], state[COUNTER]
    state[COUNTER] += 1
    return damage_roll(seed, counter, maximum_hit_damage)
