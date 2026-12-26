"""기존 호출 경로를 유지한다. 새 코드는 소유 모듈에서 직접 가져온다."""

from app.domain.player import (
    DATA as DATA,
    VERSION as VERSION,
    HEAD as HEAD,
    EPOCH as EPOCH,
    CHANNEL as CHANNEL,
    advance_version as advance_version,
    advance_cursor as advance_cursor,
    advance_player as advance_player,
    enter_channel as enter_channel,
)
