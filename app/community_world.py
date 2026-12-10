"""샘플 월드의 탐사 명령을 계정별로 저장하고 worker에서 정산한다."""
import sqlite3

from slime_core.movement import permits_adjacent_step
from slime_core.rewards import apply_currency_reward


def migrate_world_tables(database):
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


def enter_world(database, player_id, world, surface):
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


def submit_exploration(database, player_id, request_id, revision, world):
    with database:
        database.execute("BEGIN IMMEDIATE")
        previous = database.execute("""SELECT revision, reward, settled FROM community_explorations
                                    WHERE player_id=? AND request_id=?""", (player_id, request_id)).fetchone()
        if previous:
            if previous[0] != revision:
                raise ValueError("다른 탐사에 사용한 요청 ID입니다.")
            return {"requestId": request_id, "reward": previous[1], "settled": bool(previous[2])}
        current = database.execute("SELECT revision FROM community_explorers WHERE player_id=?", (player_id,)).fetchone()
        if not current or current[0] != revision:
            raise ValueError("현재 월드 상태를 확인한 뒤 탐사를 시작하세요.")
        try:
            database.execute("""INSERT INTO community_explorations(player_id,request_id,revision,reward)
                             VALUES (?,?,?,?)""", (player_id, request_id, revision, world.fixed_reward_amount))
        except sqlite3.IntegrityError as error:
            raise ValueError("진행 중인 탐사가 있습니다.") from error
    return {"requestId": request_id, "reward": world.fixed_reward_amount, "settled": False}


def settle_next_exploration(database):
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


def move_in_world(database, player_id, destination, revision, surface):
    with database:
        database.execute("BEGIN IMMEDIATE")
        current = database.execute("""SELECT p.column_index, p.row_index, e.revision FROM community_positions p
                                   JOIN community_explorers e USING(player_id) WHERE player_id=?""", (player_id,)).fetchone()
        if not current or current[2] != revision:
            raise ValueError("현재 월드 상태를 확인한 뒤 이동하세요.")
        if database.execute("SELECT 1 FROM community_explorations WHERE player_id=? AND settled=0", (player_id,)).fetchone():
            raise ValueError("탐사가 끝난 뒤 이동하세요.")
        if not permits_adjacent_step({"column": current[0], "row": current[1]}, destination, surface):
            raise ValueError("인접한 통행 가능 셀을 선택하세요.")
        database.execute("UPDATE community_positions SET column_index=?, row_index=? WHERE player_id=?",
                         (destination["column"], destination["row"], player_id))
        database.execute("UPDATE community_explorers SET revision=revision+1 WHERE player_id=?", (player_id,))
