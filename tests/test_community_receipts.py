"""SQLite 공개 샘플의 접수·정산·재접속 계약을 별도 DB에서 검증한다."""

import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from app.community_accounts import (
    create_player_account,
    migrate_account_tables,
    open_community_database,
)
from app.community_world import (
    enter_world,
    migrate_world_tables,
    settle_next_exploration,
    submit_exploration,
)
from app.world_table import CommunityWorldTable, load_community_map

SAMPLE_MAP_PATH = Path(__file__).resolve().parents[1] / "config/community-map.yaml"


class CommunityReceiptTests(TestCase):
    def test_interrupted_settlement_retries_once_with_original_reward(self):
        world = CommunityWorldTable("a1", 17)
        surface = load_community_map(SAMPLE_MAP_PATH)
        request_id = str(uuid4())
        with TemporaryDirectory() as directory:
            path = Path(directory) / "world.sqlite"
            with closing(open_community_database(path)) as db:
                migrate_account_tables(db)
                migrate_world_tables(db)
                player_id = create_player_account(db, "explorer", "sample-password")
                initial = enter_world(db, player_id, world, surface)
                self.assertEqual(initial["revision"], 0)
                receipt = submit_exploration(db, player_id, request_id, 0, world)
                self.assertEqual(receipt, dict(requestId=request_id, reward=17, settled=False))
                # 잔고 갱신 뒤 영수증 쓰기만 실패시키면 두 변경이 함께 취소돼야 한다.
                db.execute("""CREATE TEMP TRIGGER interrupt_settlement
                    BEFORE UPDATE OF settled ON community_explorations
                    BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
                with self.assertRaisesRegex(sqlite3.IntegrityError, "interrupted"):
                    settle_next_exploration(db)
            with closing(open_community_database(path)) as db:
                changed_world = CommunityWorldTable("a1", 99)
                self.assertEqual(
                    enter_world(db, player_id, changed_world, surface),
                    dict(initial, pendingExploration=request_id),
                )
                self.assertEqual(submit_exploration(db, player_id, request_id, 0, changed_world), receipt)
                with self.assertRaises(ValueError):
                    submit_exploration(db, player_id, request_id, 1, changed_world)
                self.assertTrue(settle_next_exploration(db))
                self.assertFalse(settle_next_exploration(db))
                self.assertEqual(
                    submit_exploration(db, player_id, request_id, 0, changed_world),
                    dict(receipt, settled=True),
                )
                self.assertEqual(
                    enter_world(db, player_id, changed_world, surface), dict(initial, coins=17, revision=1)
                )
