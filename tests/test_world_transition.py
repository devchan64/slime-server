from unittest import TestCase
from unittest.mock import MagicMock, patch

from psycopg import IntegrityError, OperationalError
from psycopg.errors import LockNotAvailable

from app.application import season_start


class WorldTransitionTests(TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.fields = {season_start.WORLD_START: {}}
        self.rows = [dict(player_id=str(index), season_id="old") for index in range(4)]
        series = dict(serviceStatus="OPEN", worldId="world", worldSeasonId="next")
        self.enterContext(patch.object(season_start, "policy", return_value=(series, {})))
        self.enterContext(patch.object(season_start, "pending", return_value=self.rows))
        self.gear = self.enterContext(patch.object(season_start.world_equipment, "definition"))
        self.prepare = self.enterContext(patch.object(season_start, "prepare"))

    def test_unavailable_gear_holds_batch_before_player_locks(self):
        self.gear.return_value = None
        with self.assertLogs(level="WARNING") as events:
            self.assertEqual(season_start.tick(self.db, self.fields), 0)
        self.assertEqual(len(events.output), 1)
        self.db.transaction.assert_not_called()
        self.prepare.assert_not_called()

    def test_bad_record_and_busy_player_do_not_prevent_next_transition(self):
        self.prepare.side_effect = [IntegrityError(), LockNotAvailable(), ValueError(), True]
        with self.assertLogs(level="ERROR") as events:
            self.assertEqual(season_start.tick(self.db, self.fields), 1)
        self.assertEqual(len(events.output), 2)
        self.assertEqual(self.db.transaction.call_count, 4)
        self.assertEqual(self.prepare.call_args.args[3], self.rows[-1])

    def test_commit_failure_is_not_counted(self):
        self.prepare.return_value = True
        self.db.transaction.return_value.__exit__.side_effect = [IntegrityError(), False, False, False]
        with self.assertLogs(level="ERROR"):
            self.assertEqual(season_start.tick(self.db, self.fields), 3)

    def test_connection_loss_stops_processing(self):
        self.prepare.side_effect = OperationalError()
        with self.assertRaises(OperationalError):
            season_start.tick(self.db, self.fields)
        self.prepare.assert_called_once()
