"""다른 도메인에 인증 비밀 없이 제공하는 Identity 계정 조회 계약."""


def account_identity_exists(current_database_connection, requested_account_identifier):
    """Cognito 주체에 연결된 게임 플레이어가 존재하는지 확인한다."""
    if not isinstance(requested_account_identifier, str) or not requested_account_identifier.strip():
        raise ValueError('조회할 계정 식별자가 필요합니다.')
    return current_database_connection.execute(
        'SELECT EXISTS (SELECT 1 FROM game.cognito_players WHERE player_id=%s) AS present',
        (requested_account_identifier,)).fetchone()['present']
