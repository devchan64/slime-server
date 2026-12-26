"""쪽지 소유권과 참여자 잠금 순서를 확인하고 서버 시각을 확정한다."""

from contextlib import contextmanager

from app import rule_codes
from app.application.sessions import lock_session, selected_roster
from app.db import connect
from app.postgres_game_messages import (
    lock_direct_message_participants,
    read_direct_message_timestamp,
)
from app.rule_errors import require

DIRECT_MESSAGE_MAXIMUM_SEQUENCE = 9223372036854775807


@contextmanager
def open_direct_message_session(token, peer=None):
    with connect() as db:
        session = lock_session(db, token)
        owner = session["user_id"]
        # 서로 동시에 전송할 때도 두 플레이어를 동일한 순서로 잠근다.
        if peer is not None:
            selected = db.execute(
                "SELECT player_id FROM game.story_characters WHERE owner_id=%s AND selected", (owner,)
            ).fetchone()
            sender = selected["player_id"] if selected else owner
            lock_direct_message_participants(db, sender, peer)
        _, player, _ = selected_roster(db, session)
        require(
            not player["active"] and (peer is None or sender == player["id"]),
            rule_codes.INVALID_STATE,
            "현재 캐릭터와 접속 상태를 확인하세요.",
        )
        yield db, player["id"], read_direct_message_timestamp(db)


def parse_direct_message_sequence(current_cursor_value):
    if current_cursor_value is None:
        return DIRECT_MESSAGE_MAXIMUM_SEQUENCE
    require(
        type(current_cursor_value) is str
        and current_cursor_value.isascii()
        and current_cursor_value.isdecimal()
        and 1 <= len(current_cursor_value) <= 19
        and 0 < int(current_cursor_value) <= DIRECT_MESSAGE_MAXIMUM_SEQUENCE,
        rule_codes.DIRECT_MESSAGE_REJECTED,
        "메시지 순번이 올바르지 않습니다.",
        422,
    )
    return int(current_cursor_value)
