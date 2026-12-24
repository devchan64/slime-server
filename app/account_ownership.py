"""서버의 캐릭터 등록 정보로 계정 보관함 소유자를 확인한다."""


def account_owner(connection, player_id):
    row = connection.execute('SELECT owner_id FROM game.story_characters WHERE player_id=%s',
                             (player_id,)).fetchone()
    return row['owner_id'] if row else player_id
