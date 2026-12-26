"""상태와 이벤트는 같은 연결에서 쓴다. 커밋·롤백은 명령의 호출자가 담당한다."""

from psycopg.types.json import Jsonb

from app.domain.player import CHANNEL, DATA, EPOCH, HEAD

FIELD_STREAM = "field-1"
PLAYER_ID = "id"


def save_progress(db, player_id, data):
    """잠근 행의 커서를 전진시킨다. 파티 동기화는 이벤트 없이도 저장한다."""
    db.execute("UPDATE game.players SET data=%s,head=head+1 WHERE id=%s", (Jsonb(data), player_id))


def save_travel(db, player):
    """채널 전환 시 초기화한 커서를 그대로 저장한다."""
    db.execute(
        "UPDATE game.players SET data=%s,channel=%s,epoch=%s,head=%s WHERE id=%s",
        (Jsonb(player[DATA]), player[CHANNEL], player[EPOCH], player[HEAD], player[PLAYER_ID]),
    )


def append_state(db, player, state, now):
    payload = Jsonb(dict(state, stream=FIELD_STREAM))
    db.execute(
        "INSERT INTO game.events(player,epoch,seq,payload,created) VALUES (%s,%s,%s,%s,%s)",
        (player[PLAYER_ID], player[EPOCH], player[HEAD], payload, now),
    )
