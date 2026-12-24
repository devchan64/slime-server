"""전투 생성 시 진영별 후보 타일에서 인원수만큼 중복 없이 추첨한다."""
from copy import deepcopy
from random import SystemRandom

BATTLE_POSITION_RANDOMIZER = SystemRandom()


def select_battle_positions(current_field_definition, current_ally_count, current_enemy_count):
    current_selected_positions = {}
    for current_side_identifier, current_spawn_key, current_participant_count in (
        ('ally', 'allySpawns', current_ally_count), ('enemy', 'enemySpawns', current_enemy_count)
    ):
        current_candidate_positions = current_field_definition[current_spawn_key]
        if type(current_participant_count) is not int or current_participant_count < 1:
            raise ValueError(f'전투 참가 수는 양의 정수여야 합니다: {current_side_identifier}')
        if current_participant_count > len(current_candidate_positions):
            raise ValueError(f'전투 참가 수가 시작 가능 타일 수를 초과합니다: {current_side_identifier}')
        current_candidate_keys = [(current_position_record['column'], current_position_record['row']) for current_position_record in current_candidate_positions]
        if len(set(current_candidate_keys)) != len(current_candidate_keys):
            raise ValueError(f'시작 가능 타일에 중복이 있습니다: {current_side_identifier}')
        current_selected_positions[current_side_identifier] = deepcopy(BATTLE_POSITION_RANDOMIZER.sample(current_candidate_positions, current_participant_count))
    current_ally_candidates = {(current_position_record['column'], current_position_record['row']) for current_position_record in current_field_definition['allySpawns']}
    current_enemy_candidates = {(current_position_record['column'], current_position_record['row']) for current_position_record in current_field_definition['enemySpawns']}
    if current_ally_candidates & current_enemy_candidates:
        raise ValueError('양 진영의 시작 가능 타일이 겹칩니다.')
    return current_selected_positions
