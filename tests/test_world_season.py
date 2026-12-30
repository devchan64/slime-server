from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock, patch

from app.application.world_access import require_season_action
from app.domain import world_season
from app.postgres_game_events import timed_event_availability
from app.rule_errors import RuleError


class WorldSeasonTests(TestCase):
    def setUp(self):
        self.start = int(datetime(2026, 1, 5, tzinfo=world_season.SEOUL).timestamp())
        self.end = self.start + 112 * 86400
        self.series = dict(worldSeasonStartsAt=self.start, worldSeasonPolicyVersion=1,
                           serviceStatus="OPEN", worldId="sample", worldSeasonId="first")
        self.data = dict(self.series, openWorldOnly=True, playMode="WORLD_STORY")
        self.player = dict(data=self.data, channel="ow:sample:first:town")
        self.enterContext(patch("app.costume_policy.policy", return_value=(self.series, {})))

    def test_korean_monday_only(self):
        self.assertEqual(world_season.schedule(self.series)["endsAt"], self.end)
        for start in (None, True, self.start + 1, self.start + 86400, self.start + 9 * 3600):
            with self.subTest(start=start), self.assertRaises(ValueError):
                world_season.schedule(dict(self.series, worldSeasonStartsAt=start))

    def test_approval_time_and_pinned_policy(self):
        for now in (self.start, self.end - 0.001):
            require_season_action(self.player, now)
        for now in (self.start - 1, self.end, self.end + 1):
            with self.subTest(now=now), self.assertRaises(RuleError):
                require_season_action(self.player, now)
        self.series["worldSeasonPolicyVersion"] = 2
        with self.assertRaises(RuleError):
            require_season_action(self.player, self.start)
        require_season_action(dict(data={}), self.end)

    def test_last_day_acceptance_and_delivery_have_different_deadlines(self):
        boundary = self.end - 86400
        self.assertTrue(world_season.allows(self.data, boundary, random_offer=True))
        self.assertFalse(world_season.allows(self.data, boundary + 1, random_offer=True))
        self.assertTrue(world_season.allows(self.data, boundary + 1))
        self.assertFalse(world_season.allows(self.data, self.end))

    def test_lock_wait_crossing_cutoff_does_not_draw_or_write(self):
        db = Mock()
        db.execute.return_value.fetchone.side_effect = [
            dict(data=self.data), dict(observed_at=self.end - 86400 + 1)
        ]
        with patch.object(timed_event_availability, "create_random_event_occurrence") as draw:
            self.assertIsNone(timed_event_availability.store_random_event_occurrence(db, "sample"))
            draw.assert_not_called()
        self.assertEqual(db.execute.call_count, 2)
        self.assertNotIn("randomEventOccurrences", self.data)

    def test_unresolved_battle_review_keeps_original_cutoff(self):
        from app.application.season_battles import hold

        for elapsed, next_day in ((599, 1), (600, 1), (86399, 1), (86400, 2), (259201, 4)):
            with self.subTest(elapsed=elapsed):
                hold(self.data, "sample", self.end, self.end + elapsed, "BATTLE_RECORD_MISMATCH")
                record = self.data["worldBattleHold"]
                self.assertEqual(record["since"], self.end)
                self.assertEqual(record["operatorReviewAt"], self.end + 600)
                self.assertEqual(record["nextReviewAt"], self.end + next_day * 86400)
                self.assertNotIn("result", record)


class ChoiceWindowTests(TestCase):
    def test_absent_player_cannot_reopen_an_expired_selection(self):
        start = world_season.DURATION
        end = start + world_season.DURATION
        first = world_season.choice_window("one", start, end-7*86400)
        self.assertEqual(first["choiceEndsAt"], end)
        self.assertFalse(first["recovery"])
        later = world_season.choice_window("two", end, end+300, first)
        self.assertEqual(later["sourceSeasonId"], "two")
        self.assertTrue(later["previousChoiceExpired"])

    def test_late_preparation_preserves_the_remainder_only(self):
        start = world_season.DURATION
        end = start + world_season.DURATION
        first = world_season.choice_window("one", start, end-2*86400)
        later = world_season.choice_window("two", end, end+300, first)
        self.assertEqual(later["choiceEndsAt"], end+300+5*86400)
        self.assertEqual(later["preparedAt"], end-2*86400)
        self.assertEqual(later["sourceSeasonId"], "one")
        self.assertTrue(later["recovery"])
        following = end+world_season.DURATION
        expired = world_season.choice_window("three", following, following, later)
        self.assertEqual(expired["sourceSeasonId"], "three")
        self.assertFalse(expired["recovery"])

    def test_entire_missed_settlement_has_seven_days_from_recovery(self):
        now = world_season.DURATION*3
        result = world_season.choice_window("one", world_season.DURATION, now)
        self.assertEqual(result["choiceEndsAt"], now+7*86400)
        self.assertTrue(result["recovery"])
