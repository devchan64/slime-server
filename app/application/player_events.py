"""플레이어 저장 후 같은 트랜잭션에서 조회 결과를 이벤트에 기록한다."""

from app.application.player_view import snapshot
from app.repositories.players import append_state, save_progress
from app.domain.player import advance_player


def publish(db, session, player, now):
    """호출자가 잠금을 유지한다. 스냅샷 생성 실패 시 바깥 트랜잭션이 저장도 취소한다."""
    pid, data = player["id"], player["data"]
    advance_player(player)
    save_progress(db, pid, data)
    state = snapshot(db, session, player)
    append_state(db, player, state, now)
    return state
