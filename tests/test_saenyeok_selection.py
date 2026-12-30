from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace

from app.application.story_completion import garam_completed
from app.postgres_game_players import select
from app.rule_errors import RuleError


class SaenyeokSelectionTest(TestCase):
    def setUp(self):
        self.scenes = ["sample-SC0001", "sample-SC0002"]
        self.data = dict(achievementSeasonId="initial", garamPlayback=dict(completedScenes=self.scenes))
        self.garam = dict(id="owner", data=self.data, active=False)
        self.target = dict(id="third", data=dict(achievementSeasonId="saenyeok"), active=False)
        self.session = dict(user_id="owner", generation=1)
        self.body = SimpleNamespace(fromPlayerId="owner", generation=1, mode="SEASON", seasonId="saenyeok", nickname=None)
        series = dict(seasons=dict(initial=dict(storyId="sample", sceneCount=2)))
        policy = patch("app.application.story_completion.policy", return_value=(series, {}))
        policy.start()
        self.addCleanup(policy.stop)

    def test_requires_all_distinct_scenes_and_excludes_review(self):
        self.assertTrue(garam_completed(self.garam))
        self.data["developerStoryCheckpoint"] = {}
        self.assertFalse(garam_completed(self.garam))
        del self.data["developerStoryCheckpoint"]
        self.scenes[0] = self.scenes[1]
        self.assertFalse(garam_completed(self.garam))

    def test_legacy_completion_belongs_to_this_player(self):
        self.data.pop("garamPlayback")
        scope = dict(playerId="other", seasonId="initial")
        self.data["storyPrologue"] = dict(storyId="sample", completionScope=scope, completedScenes=self.scenes)
        self.assertFalse(garam_completed(self.garam))
        scope["playerId"] = "owner"
        self.assertTrue(garam_completed(self.garam))

    @patch("app.postgres_game_players.connect")
    @patch("app.postgres_game_players.lock_roster")
    @patch("app.postgres_game_players.switch_selection")
    def test_server_checks_before_creation_and_reselection(self, switch, roster, connect):
        rows = [self.garam]
        roster.return_value = self.session, self.garam, rows
        last = self.scenes.pop()
        for existing in (False, True):
            if existing:
                rows.append(self.target)
            with self.assertRaises(RuleError) as error:
                select(self.body, None, "token")
            self.assertEqual(error.exception.status, 403)
        switch.assert_not_called()
        self.scenes.append(last)
        self.assertEqual(select(self.body, None, "token")["user_id"], "third")
        switch.assert_called_once()

    @patch("app.postgres_game_players.connect")
    @patch("app.postgres_game_players.lock_roster")
    @patch("app.postgres_game_players.switch_selection")
    @patch("app.postgres_game_players.database_time", return_value=100)
    @patch("app.application.world_entry.create")
    def test_creation_uses_separate_player_and_session(self, create, clock, switch, roster, connect):
        self.body.nickname = " Dawn "
        create.return_value = self.target
        roster.return_value = self.session, self.garam, [self.garam]
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(fields={})))
        select(self.body, request, "token")
        self.assertEqual(create.call_args.args[2].nickname, "Dawn")
        self.assertEqual(create.call_args.kwargs, dict(trace=False, saenyeok=True, account_primary=False))
        self.assertEqual(self.target["season_id"], "saenyeok")
        switch.assert_called_once_with(connect.return_value.__enter__.return_value, self.session, self.target)

    @patch("app.postgres_game_players.connect")
    @patch("app.postgres_game_players.lock_roster")
    @patch("app.postgres_game_players.switch_selection")
    def test_trace_checks_owner_for_creation_selection_and_entry(self, switch, roster, connect):
        from app.trace_story import require_garam_clear

        self.body.seasonId = "trace"
        self.target["data"]["achievementSeasonId"] = "trace"
        self.scenes.pop()
        rows = [self.garam]
        roster.return_value = self.session, self.garam, rows
        with self.assertRaises(RuleError):
            select(self.body, None, "token")
        rows.append(self.target)
        self.data["reviewGaramClearOwner"] = "other"
        with self.assertRaises(RuleError):
            select(self.body, None, "token")
        with self.assertRaises(RuleError):
            require_garam_clear(self.session, rows)
        switch.assert_not_called()
        self.data["reviewGaramClearOwner"] = "owner"
        self.assertFalse(garam_completed(self.garam))
        require_garam_clear(self.session, rows)
        select(self.body, None, "token")
        switch.assert_called_once()
