"""샘플 월드의 탐사 명령을 계정별로 저장하고 worker에서 정산한다."""
import sqlite3
from typing import TypedDict

from app.world_table import CommunityWorldTable

from slime_engine.terrain import permits_adjacent_step
from app.domain.rewards import apply_currency_reward


class WorldPosition(TypedDict):
    column: int
    row: int


class WorldSurface(TypedDict):
    columns: int
    rows: int
    start: WorldPosition
    blocked: list[WorldPosition]


class WorldSnapshot(TypedDict):
    playerId: str
    channel: str
    coins: int
    revision: int
    position: WorldPosition
    map: WorldSurface
    pendingExploration: str | None


class ExplorationReceipt(TypedDict):
    requestId: str
    reward: int
    settled: bool


def migrate_world_tables(database: sqlite3.Connection) -> None:
    """계정 테이블 준비 후 호출한다. 기존 플레이 기록은 유지한다."""
    with database:
        database.execute("""CREATE TABLE IF NOT EXISTS community_explorers (
            player_id TEXT PRIMARY KEY REFERENCES community_accounts(player_id),
            channel TEXT NOT NULL,
            coins INTEGER NOT NULL DEFAULT 0 CHECK(typeof(coins)='integer' AND coins >= 0),
            revision INTEGER NOT NULL DEFAULT 0
        )""")
        database.execute("""CREATE TABLE IF NOT EXISTS community_encounters (
            player_id TEXT PRIMARY KEY REFERENCES community_explorers(player_id),
            remaining INTEGER NOT NULL CHECK(remaining >= 0)
        )""")
        database.execute("""CREATE TABLE IF NOT EXISTS community_positions (
            player_id TEXT PRIMARY KEY REFERENCES community_explorers(player_id),
            column_index INTEGER NOT NULL,
            row_index INTEGER NOT NULL
        )""")
        database.execute("""CREATE TABLE IF NOT EXISTS community_explorations (
            player_id TEXT NOT NULL REFERENCES community_explorers(player_id),
            request_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            reward INTEGER NOT NULL CHECK(reward >= 0),
            settled INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(player_id, request_id),
            UNIQUE(player_id, revision)
        )""")


def enter_world(
    database: sqlite3.Connection, player_id: str, world: CommunityWorldTable, surface: WorldSurface,
) -> WorldSnapshot:
    """첫 입장 때만 채널과 위치를 저장한다. 조우 정보는 API의 player_world에서 합친다."""
    with database:
        database.execute("""INSERT INTO community_explorers(player_id,channel) VALUES (?,?)
                         ON CONFLICT(player_id) DO NOTHING""", (player_id, world.spawn_channel_address))
        database.execute("""INSERT INTO community_positions VALUES (?,?,?)
                         ON CONFLICT(player_id) DO NOTHING""",
                         (player_id, surface["start"]["column"], surface["start"]["row"]))
        column, row = database.execute("SELECT column_index, row_index FROM community_positions WHERE player_id=?",
                                       (player_id,)).fetchone()
        channel, coins, revision = database.execute(
            "SELECT channel, coins, revision FROM community_explorers WHERE player_id=?", (player_id,)
        ).fetchone()
        pending = database.execute(
            "SELECT request_id FROM community_explorations WHERE player_id=? AND settled=0", (player_id,)
        ).fetchone()
    return {"playerId": player_id, "channel": channel, "coins": coins, "revision": revision,
            "position": {"column": column, "row": row}, "map": surface,
            "pendingExploration": pending[0] if pending else None}


def submit_exploration(
    database: sqlite3.Connection, player_id: str, request_id: str, revision: int,
    world: CommunityWorldTable,
) -> ExplorationReceipt:
    """접수 시 보상액을 고정하고 잔액 변경은 worker에 맡긴다.

    정산 후에도 원래 요청 ID와 리비전으로 재시도할 수 있어 기존 접수부터 조회한다.
    요청 ID를 다른 리비전에 재사용하거나 현재 상태와 충돌하면 ValueError를 낸다.
    """
    with database:
        database.execute("BEGIN IMMEDIATE")
        previous = database.execute("""SELECT revision, reward, settled FROM community_explorations
                                    WHERE player_id=? AND request_id=?""", (player_id, request_id)).fetchone()
        if previous:
            original_revision, reward, settled = previous
            if original_revision != revision:
                raise ValueError("다른 탐사에 사용한 요청 ID입니다.")
            return {"requestId": request_id, "reward": reward, "settled": bool(settled)}
        current = database.execute("SELECT revision FROM community_explorers WHERE player_id=?", (player_id,)).fetchone()
        if not current or current[0] != revision:
            raise ValueError("현재 월드 상태를 확인한 뒤 탐사를 시작하세요.")
        try:
            database.execute("""INSERT INTO community_explorations(player_id,request_id,revision,reward)
                             VALUES (?,?,?,?)""", (player_id, request_id, revision, world.fixed_reward_amount))
        except sqlite3.IntegrityError as error:
            raise ValueError("진행 중인 탐사가 있습니다.") from error
    return {"requestId": request_id, "reward": world.fixed_reward_amount, "settled": False}


def settle_next_exploration(database: sqlite3.Connection) -> bool:
    """가장 오래된 미정산 건의 잔액·리비전·정산 표시를 함께 갱신한다.

    여러 worker가 같은 건을 선택하지 않도록 조회 전에 쓰기 잠금을 얻는다.
    대기 건이 없으면 False를 반환해 호출자가 다음 조회까지 대기하게 한다.
    """
    with database:
        database.execute("BEGIN IMMEDIATE")
        pending = database.execute("""SELECT player_id, request_id, reward FROM community_explorations
                                   WHERE settled=0 ORDER BY rowid LIMIT 1""").fetchone()
        if pending is None:
            return False
        player_id, request_id, reward = pending
        balance, = database.execute("SELECT coins FROM community_explorers WHERE player_id=?", (player_id,)).fetchone()
        database.execute("UPDATE community_explorers SET coins=?, revision=revision+1 WHERE player_id=?",
                         (apply_currency_reward(balance, reward), player_id))
        database.execute("UPDATE community_explorations SET settled=1 WHERE player_id=? AND request_id=?",
                         (player_id, request_id))
    return True


def move_in_world(
    database: sqlite3.Connection, player_id: str, destination: WorldPosition,
    revision: int, surface: WorldSurface,
) -> None:
    """위치와 리비전을 함께 갱신한다. 상태 불일치·탐사 중·통행 불가 시 ValueError를 낸다."""
    with database:
        database.execute("BEGIN IMMEDIATE")
        current = database.execute("""SELECT p.column_index, p.row_index, e.revision FROM community_positions p
                                   JOIN community_explorers e USING(player_id) WHERE player_id=?""", (player_id,)).fetchone()
        if current is None:
            raise ValueError("현재 월드 상태를 확인한 뒤 이동하세요.")
        column, row, current_revision = current
        if current_revision != revision:
            raise ValueError("현재 월드 상태를 확인한 뒤 이동하세요.")
        pending_exploration = database.execute(
            "SELECT 1 FROM community_explorations WHERE player_id=? AND settled=0", (player_id,)
        ).fetchone()
        if pending_exploration:
            raise ValueError("탐사가 끝난 뒤 이동하세요.")
        origin = {"column": column, "row": row}
        if not permits_adjacent_step(origin, destination, surface):
            raise ValueError("인접한 통행 가능 셀을 선택하세요.")
        database.execute("UPDATE community_positions SET column_index=?, row_index=? WHERE player_id=?",
                         (destination["column"], destination["row"], player_id))
        database.execute("UPDATE community_explorers SET revision=revision+1 WHERE player_id=?", (player_id,))
