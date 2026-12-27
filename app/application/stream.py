"""실시간 접속권 소진, 세션 갱신, 누락 이벤트 복구를 담당한다."""

import secrets

from app import rule_codes
from app.application.player_view import snapshot
from app.application.sessions import live_session, selected_roster
from app.application.stream_tickets import ticket_hash
from app.db import connect
from app.rule_errors import require
from app.domain.player import CHANNEL, EPOCH
from app.player_rest import BATTLE_ID
from app.postgres_game_battle_view import HUMAN, STORY_OPPONENT
from app.repositories.players import FIELD_STREAM, PLAYER_ID

MAX_REPLAY_EVENTS = 32
STREAM_FIELD = "stream"
CURSOR = "cursor"
GENERATION = "generation"
PLAYER_VIEW = "me"
LAST_RESULT = "lastResult"
BATTLE_VIEW = "battle"
BATTLE_UNITS = "units"
APPEARANCE = "appearance"
SIZE_CLASS = "sizeClass"
REQUIRED_BATTLE_FIELDS = frozenset(("field", "log", "tactics", "order", "index"))
EVENT_PAYLOAD = "payload"
EVENT_SEQUENCE = "seq"
STATE_FRAME = "state"
SNAPSHOT_FRAME = "snapshot"
RESUMED_FRAME = "resumed"
SERVER_TIME = "serverTime"


def consume(secret):
    with connect() as db:
        grant = db.execute(
            """DELETE FROM game.tickets WHERE hash=%s AND expires>extract(epoch FROM clock_timestamp())
            RETURNING player,generation""",
            (ticket_hash(secret),),
        ).fetchone()
        require(grant, rule_codes.INVALID_TICKET, "다시 접속하세요.", 401)
        grant["connection"] = "auto:" + secrets.token_hex(24)
        return grant


def refresh_connection(db, grant):
    key = grant.get("connection")
    if not key:
        return
    if grant.get("registered"):
        lease = db.execute(
            """SELECT expires-extract(epoch FROM clock_timestamp()) AS remaining
            FROM game.tickets WHERE hash=%s""",
            (key,),
        ).fetchone()
        if lease and lease["remaining"] > 3:
            return
        if not lease or lease["remaining"] <= 0:
            # An interrupted stream cannot revive a previous automatic battle.
            key = grant["connection"] = "auto:" + secrets.token_hex(24)
        else:
            db.execute("DELETE FROM game.tickets WHERE hash=%s", (key,))
    grant["registered"] = True
    db.execute(
        """INSERT INTO game.tickets(hash,player,generation,expires)
        VALUES (%s,%s,%s,extract(epoch FROM clock_timestamp())+5) ON CONFLICT DO NOTHING""",
        (key, grant["player"], grant["generation"]),
    )


def disconnect(grant):
    with connect() as db:
        db.execute("DELETE FROM game.tickets WHERE hash=%s", (grant["connection"],))


def can_replay_battle(battle: object) -> bool:
    """구형 전투의 시트 ID가 외형 분류로 해석되면 전장 배치가 중단된다."""
    if battle is None:
        return True
    if not isinstance(battle, dict) or not REQUIRED_BATTLE_FIELDS.issubset(battle):
        return False
    units = battle.get(BATTLE_UNITS, [])
    if not isinstance(units, list):
        return False
    for unit in units:
        if not isinstance(unit, dict):
            return False
        if unit.get(STORY_OPPONENT) and (unit.get(APPEARANCE) != HUMAN or not unit.get(SIZE_CLASS)):
            return False
    return True


def can_replay_event(data: object, *, sequence: int, player_id, mark: dict, current: dict) -> bool:
    """같은 접속과 채널의 연속 이벤트만 허용한다. 구형 정산을 먼저 보내면 복원 결과가 무시된다."""
    if not isinstance(data, dict) or data.get(STREAM_FIELD) != FIELD_STREAM:
        return False
    if data.get(CURSOR) != sequence or data.get(GENERATION) != mark[GENERATION] or data.get(EPOCH) != mark[EPOCH]:
        return False
    player = data.get(PLAYER_VIEW)
    if not isinstance(player, dict) or player.get(PLAYER_ID) != player_id or data.get(CHANNEL) != current[CHANNEL]:
        return False
    latest = current.get(LAST_RESULT)
    recorded = data.get(LAST_RESULT)
    if latest and isinstance(recorded, dict) and recorded.get(BATTLE_ID) == latest.get(BATTLE_ID):
        if recorded != latest or player.get(LAST_RESULT) != latest:
            return False
    return can_replay_battle(data.get(BATTLE_VIEW))


def delivery(grant, resume, last_version):
    pid, generation = grant["player"], grant[GENERATION]
    with connect() as db:
        session = live_session(db, pid, generation)
        _, player, _ = selected_roster(db, session)
        require(player[PLAYER_ID] == pid, rule_codes.SESSION_EXPIRED, "캐릭터가 변경되었습니다.", 401)
        refresh_connection(db, grant)
        current = snapshot(db, session, player)
        head, epoch = current[CURSOR], current[EPOCH]
        mark = dict(generation=generation, epoch=epoch, cursor=head)
        revision = (
            current["version"],
            current["members"],
            current["spectating"],
            current["storyBattles"],
            current["spectatorChatRevision"],
            current[PLAYER_VIEW].get("spectatorResult"),
        )
        fallback = ([dict(type=SNAPSHOT_FRAME, state=current)], mark, revision)
        if not resume or resume[GENERATION] != generation or resume[EPOCH] != epoch:
            return fallback
        cursor = resume[CURSOR]
        if not 0 <= head - cursor <= MAX_REPLAY_EVENTS:
            return fallback
        if cursor == head:
            if last_version != revision:
                return fallback
            return [], mark, last_version
        rows = db.execute(
            """SELECT seq,payload FROM game.events WHERE player=%s AND epoch=%s
                             AND seq>%s AND seq<=%s ORDER BY seq""",
            (pid, epoch, cursor, head),
        ).fetchall()
        if len(rows) != head - cursor:
            return fallback
        frames = []
        for seq, row in enumerate(rows, cursor + 1):
            data = row[EVENT_PAYLOAD]
            if row[EVENT_SEQUENCE] != seq or not can_replay_event(
                data, sequence=seq, player_id=pid, mark=mark, current=current,
            ):
                return fallback
            frames.append(dict(type=STATE_FRAME, state={k: v for k, v in data.items() if k != STREAM_FIELD}))
        # 조회 시각을 제외한 마지막 상태가 다르면 중간 이벤트도 보내지 않는다.
        final_state = frames[-1][STATE_FRAME]
        recorded_time = final_state.get(SERVER_TIME)
        if not recorded_time or final_state != dict(current, serverTime=recorded_time):
            return fallback
        if last_version is None:
            frames.insert(0, dict(type=RESUMED_FRAME, **resume))
        return frames, mark, revision


def socket_presence(grant, fields, activity):
    from app.application.world_entry import update_presence

    with connect() as db:
        session = live_session(db, grant["player"], grant["generation"])
        _, player, _ = selected_roster(db, session)
        require(player["id"] == grant["player"], rule_codes.SESSION_EXPIRED, "캐릭터가 변경되었습니다.", 401)
        update_presence(db, session, player, activity, fields)
        return dict(epoch=player["epoch"], cursor=player["head"], generation=session["generation"])
