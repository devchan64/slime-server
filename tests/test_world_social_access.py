from unittest import TestCase
from unittest.mock import Mock, patch

from app.application import chat, player_view, spectating, world_entry
from app.application.world_access import require_current_channel
from app.rule_errors import RuleError


class SocialAccess(TestCase):
    def setUp(self):
        self.series = dict(serviceStatus="OPEN", worldId="sample", worldSeasonId="first")
        self.player = dict(id="hero", active=False, channel="ow:sample:first:town", epoch=1,
                           data=dict(openWorldOnly=True, playMode="WORLD_STORY", mode="FIELD",
                                     worldId="sample", worldSeasonId="first"))
        policy = patch("app.costume_policy.policy", return_value=(self.series, {}))
        policy.start()
        self.addCleanup(policy.stop)

    def test_closed_and_rotated_season_prevent_reading_old_battle_and_snapshot(self):
        db = Mock()
        require_current_channel(self.player)
        for changes in (dict(serviceStatus="PREPARING"), dict(worldSeasonId="second"), dict(worldId="other")):
            with self.subTest(changes=changes), patch.dict(self.series, changes):
                with self.assertRaises(RuleError):
                    spectating.active_room(db, self.player, "battle")
                with self.assertRaises(RuleError):
                    player_view.snapshot(db, {}, self.player)
                with self.assertRaises(RuleError):
                    world_entry.update_presence(db, {}, self.player, True, {})
                db.execute.assert_not_called()

    def test_chat_rechecks_the_channel_before_reading_or_locking_messages(self):
        session = dict(user_id="account", generation=1)
        with patch.object(chat, "selected_roster", return_value=(session, self.player, [])):
            for write in (False, True):
                db = Mock()
                db.execute.return_value.fetchone.side_effect = [
                    dict(player_id="hero"), dict(map_definition_id="town")
                ]
                self.player["channel"] = "town"
                with self.assertRaises(RuleError):
                    chat.room_context(db, session, write)
                self.assertEqual(db.execute.call_count, 2)

    def test_story_cannot_read_world_even_when_service_open(self):
        require_current_channel(dict(data={}, channel="town"))
        with self.assertRaises(RuleError):
            require_current_channel(dict(data={}, channel=self.player["channel"]))

    def test_replay_after_travel_but_not_after_season_change(self):
        from app.application.world_access import replay_state

        receipt = dict(state=dict(channel=dict(id="ow:sample:first:forest")))
        self.assertIs(replay_state(self.player, receipt), receipt)
        for channel in ("ow:sample:past:town", "town", "ow:other:first:town", None):
            with self.subTest(channel=channel), self.assertRaises(RuleError):
                replay_state(self.player, dict(state=dict(channel=dict(id=channel))))
        self.series["serviceStatus"] = "PREPARING"
        with self.assertRaises(RuleError):
            replay_state(self.player, receipt)
