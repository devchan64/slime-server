"""전투 준비 기한을 같은 저장 트랜잭션에서 영속 색인한다."""
from app.domain import game_states
from math import isfinite


def synchronize_battle_preparation_deadline(current_database_connection, current_battle_record):
    current_battle_identifier = current_battle_record['id']
    if current_battle_record['status'] != game_states.BATTLE_PREPARING:
        current_database_connection.execute('DELETE FROM game.battle_preparation_deadlines WHERE battle_id=%s',
            (current_battle_identifier,))
        return
    current_deadline_timestamp = current_battle_record['preparationDeadline']
    if type(current_deadline_timestamp) not in (int,float) or not isfinite(current_deadline_timestamp) or current_deadline_timestamp<0:
        raise ValueError('전투 준비 만료 시각이 올바르지 않습니다.')
    current_saved_record = current_database_connection.execute('''
        INSERT INTO game.battle_preparation_deadlines(battle_id,channel_id,due_at) VALUES (%s,%s,%s)
        ON CONFLICT (battle_id) DO NOTHING RETURNING channel_id,due_at''',
        (current_battle_identifier,current_battle_record['channel'],current_deadline_timestamp)).fetchone()
    if current_saved_record is None:
        current_saved_record = current_database_connection.execute(
            'SELECT channel_id,due_at FROM game.battle_preparation_deadlines WHERE battle_id=%s',
            (current_battle_identifier,)).fetchone()
    if current_saved_record != dict(channel_id=current_battle_record['channel'],due_at=current_deadline_timestamp):
        raise ValueError('기존 전투 준비의 채널·만료 시각을 변경할 수 없습니다.')


def remove_obsolete_preparation_deadlines(current_database_connection, current_channel_identifier):
    """구 실행기에서 종료한 전투의 파생 행도 채널 잠금 안에서 정리한다."""
    current_database_connection.execute('''DELETE FROM game.battle_preparation_deadlines AS deadlines
        USING game.battles AS battles WHERE deadlines.battle_id=battles.id
        AND deadlines.channel_id=%s AND battles.data->>'status' != %s ''',
        (current_channel_identifier, game_states.BATTLE_PREPARING))
