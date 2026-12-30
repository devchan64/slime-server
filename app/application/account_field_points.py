"""계정 ID와 같은 플레이어 행에 FP를 보관한다. 캐릭터 선택과 독립적으로 유지한다."""

from contextlib import contextmanager

from psycopg.types.json import Jsonb

from app import rule_codes
from app.account_ownership import account_owner
from app.channel_jobs import database_time
from app.domain import field_points as fp
from app.domain.player import DATA
from app.repositories.players import PLAYER_ID
from app.rule_errors import require

ACCOUNT_ROW = "_fieldPointOwner"
LEGACY = "legacyCharacterFieldPoints"
KEYS = (fp.BALANCE, fp.UPDATED_AT, fp.LOGIN_DATE, fp.FRACTION, fp.PRECISION_VERSION)


def values(data):
    return {key: data[key] for key in KEYS if key in data}


def save_balance(db, owner, points):
    """계정과 명단 잠금 안에서 FP 필드만 변경한다. 실패하면 호출자의 명령도 롤백된다."""
    db.execute(
        "UPDATE game.players SET data=(data - %s::text[]) || %s WHERE id=%s",
        (list(KEYS), Jsonb(points), owner[PLAYER_ID]),
    )
    owner[DATA].update(points)


def consolidate_previous(db, owner, current, previous):
    """기본 행이 비어 있으면 선택 캐릭터, 소유 ID 순서로 한 잔액만 복구한다."""
    points = values(owner[DATA]) or values(current[DATA]) or values(previous[0][DATA])
    now = database_time(db)
    if set(points) == {fp.BALANCE}:
        points[fp.UPDATED_AT] = now
        points[fp.LOGIN_DATE] = None
    fp.initialize(points, now)
    dates = [row[DATA].get(fp.LOGIN_DATE) for row in [owner, *previous]]
    points[fp.LOGIN_DATE] = max(filter(None, dates), default=None)
    fp.initialize(points, now)
    save_balance(db, owner, points)
    for row in previous:
        data = row[DATA]
        data.setdefault(LEGACY, values(data))
        for key in KEYS:
            data.pop(key, None)
        db.execute(
            "UPDATE game.players SET data=(data - %s::text[]) || %s WHERE id=%s",
            (list(KEYS), Jsonb({LEGACY: data[LEGACY]}), row[PLAYER_ID]),
        )


def bind_account(db, owner_id, current, characters):
    """기존 독립 잔액은 최초 명단 잠금 때 한 번만 보관한다. 합산하거나 재지급하지 않는다."""
    owner = next((row for row in characters if row[PLAYER_ID] == owner_id), None)
    require(owner, rule_codes.PLAYER_REQUIRED, "FP를 보관하는 계정의 기본 캐릭터를 확인하세요.")
    previous = [row for row in characters if row is not owner and values(row[DATA])]
    if previous:
        consolidate_previous(db, owner, current, previous)
    current[ACCOUNT_ROW] = owner if current is not owner else None


def lock_battle_account(db, player):
    """자동 전투와 다른 파티원이 여는 턴은 진행자 행을 이미 잠갔다. 계정 행 경합 시 기다리지 않는다."""
    if ACCOUNT_ROW in player:
        return True
    owner_id = account_owner(db, player[PLAYER_ID])
    if owner_id == player[PLAYER_ID]:
        player[ACCOUNT_ROW] = None
        return True
    owner = db.execute(
        "SELECT id,data FROM game.players WHERE id=%s FOR UPDATE SKIP LOCKED", (owner_id,)
    ).fetchone()
    if not owner:
        return False
    bind_account(db, owner_id, player, [owner, player])
    return True


def require_field_action(db, player, now):
    """자연 회복으로 빚이 해소되면 즉시 허용한다. 조작 차단 자체로 잔액을 정산하지 않는다."""
    points = for_view(db, player)
    if fp.BALANCE in points:
        require(
            fp.recovery_view(points, now)[fp.BALANCE] >= 0,
            rule_codes.INSUFFICIENT_FP,
            "FP가 음수입니다. 회복 후 필드 행동을 시도하세요.",
        )


@contextmanager
def for_command(db, player):
    """도메인 함수에만 공유 값을 노출하고 캐릭터 저장 전 분리한다. 실패 시 계정에 쓰지 않는다."""
    owner = player.get(ACCOUNT_ROW)
    if owner is None:
        yield
        return
    data = player[DATA]
    before = values(owner[DATA])
    data.update(before)
    try:
        yield
        after = values(data)
        if after != before:
            fp.initialize(after, after[fp.UPDATED_AT])
            save_balance(db, owner, after)
    finally:
        for key in KEYS:
            data.pop(key, None)


def for_view(db, player):
    """스트림과 자동 전투는 명단을 거치지 않으므로 등록된 계정의 잔액을 읽는다."""
    if ACCOUNT_ROW in player:
        owner = player[ACCOUNT_ROW] or player
        return values(owner[DATA])
    row = db.execute(
        """SELECT p.data FROM game.story_characters s JOIN game.players p ON p.id=s.owner_id
        WHERE s.player_id=%s AND s.owner_id<>s.player_id""",
        (player[PLAYER_ID],),
    ).fetchone()
    return values((row or player)[DATA])
