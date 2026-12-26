"""외부 인증 제공자가 검증을 마친 주체에 한해 게임 세션을 조회한다."""
from app import rule_codes
from app.rule_errors import require


def lock_cognito_player(current_connection,current_identity):
    current_record = current_connection.execute("""SELECT player_id FROM game.cognito_players
        WHERE issuer=%s AND subject=%s FOR UPDATE""",(current_identity.issuer,current_identity.subject)).fetchone()
    require(current_record,rule_codes.SESSION_EXPIRED,'게임 세션이 없습니다.',401)
    return current_record['player_id']


def read_cognito_game_session(current_identity,current_connection):
    current_record = current_connection.execute("""SELECT p.id,p.generation FROM game.cognito_players AS a
        JOIN game.cognito_sessions AS s ON s.player_id=a.player_id
        LEFT JOIN game.story_characters AS roster ON roster.owner_id=a.player_id AND roster.selected
        JOIN game.players AS p ON p.id=coalesce(s.character_id,s.player_id) AND p.generation=s.generation
          AND p.id=coalesce(roster.player_id,a.player_id)
        WHERE a.issuer=%s AND a.subject=%s AND s.token_family=%s AND p.active""",
        (current_identity.issuer,current_identity.subject,current_identity.token_family)).fetchone()
    require(current_record,rule_codes.SESSION_EXPIRED,'게임 세션이 종료되었습니다. 다시 로그인하세요.',401)
    return current_record['id'],current_record['generation']
