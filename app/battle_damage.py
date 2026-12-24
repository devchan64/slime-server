"""전투별 비공개 상태로 피해를 재현한다. 미리보기와 AI는 난수를 소비하지 않는다."""
from random import Random
from secrets import token_hex


def initialize_damage_random(current_battle_state):
    current_battle_state['damageRandom'] = dict(seed=token_hex(32), counter=0)


def roll_attack_damage(current_battle_state, maximum_hit_damage):
    if current_battle_state is None or 'damageRandom' not in current_battle_state:
        return maximum_hit_damage
    damage_random_state = current_battle_state['damageRandom']
    current_random_source = Random(f"{damage_random_state['seed']}:{damage_random_state['counter']}")
    damage_random_state['counter'] += 1
    return current_random_source.randint(1, maximum_hit_damage)
