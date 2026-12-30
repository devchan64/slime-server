from unittest import TestCase
from unittest.mock import patch

from app.application import costumes


class WorldQualificationTests(TestCase):
    def setUp(self):
        self.series = dict(serviceStatus="PREPARING", seasons=dict(initial=dict(
            storyId="sample", number=1, sceneCount=2,
            episodes=[dict(id="first", end=1, ko="처음", en="First"),
                      dict(id="last", end=2, ko="끝", en="Last")])))
        self.data = dict(achievementSeasonId="initial", garamPlayback=dict(
            completedScenes=["sample-SC0001", "sample-SC0002"]))
        self.player = dict(id="sample", data=self.data)

    def view(self):
        with patch.object(costumes, "policy", return_value=(self.series, {})):
            return costumes.world_qualification(self.player)

    def test_preparing_keeps_qualification_without_entry(self):
        status = self.view()
        self.assertTrue(status["qualified"])
        self.assertFalse(status["unlocked"])
        self.series["serviceStatus"] = "OPEN"
        self.assertTrue(self.view()["unlocked"])

    def test_duplicate_ending_does_not_replace_missing_scene(self):
        self.series["serviceStatus"] = "OPEN"
        self.data["garamPlayback"]["completedScenes"] = ["sample-SC0002"] * 2
        status = self.view()
        self.assertFalse(status["qualified"])
        self.assertFalse(status["unlocked"])
        self.assertEqual(status["progress"]["percent"], 50)
        self.assertEqual([row["id"] for row in status["remaining"]], ["first"])

    def test_review_and_unregistered_profiles_cannot_unlock(self):
        self.series["serviceStatus"] = "OPEN"
        self.data["developerStoryCheckpoint"] = True
        self.assertFalse(self.view()["unlocked"])
        self.data.pop("developerStoryCheckpoint")
        self.data["achievementSeasonId"] = "unknown"
        self.assertFalse(self.view()["unlocked"])

    def test_preparing_rejects_direct_selection_before_any_write(self):
        from unittest.mock import Mock
        from app.postgres_game_players import select_world_character
        from app.rule_errors import RuleError
        db = Mock()
        with patch.object(costumes, "policy", return_value=(self.series, {})):
            with self.assertRaises(RuleError) as rejected:
                select_world_character(db, {}, {}, [], None, None)
        self.assertEqual(rejected.exception.status, 403)
        db.execute.assert_not_called()

    def test_creation_uses_owned_completion_and_binds_one_slot(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from app import postgres_game_players as players
        from app.application import world_entry
        from app.rule_errors import RuleError

        self.series["serviceStatus"] = "OPEN"
        self.series.update(worldSeasonStartsAt=313200, worldSeasonPolicyVersion=1)
        self.player.update(active=False, open_world_player_id=None)
        db = Mock()
        db.execute.return_value.rowcount = 1
        session = dict(user_id="sample", generation=1)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(fields={})))
        body = players.Selection(mode="WORLD_STORY", seasonId="initial", nickname=" World ",
                                 fromPlayerId="sample", generation=1)
        target = dict(id="new", data=dict(openWorldOnly=True), active=False)
        args = db, session, self.player, [self.player], body, request
        with patch.object(costumes, "policy", return_value=(self.series, {})), \
                patch.object(players, "database_time", return_value=313200), \
                patch.object(world_entry, "create", return_value=target) as create:
            self.data["garamPlayback"]["completedScenes"].pop()
            with self.assertRaises(RuleError):
                players.select_world_character(*args)
            db.execute.assert_not_called()
            self.data["garamPlayback"]["completedScenes"].append("sample-SC0002")
            self.assertEqual(players.select_world_character(*args)["season_id"], "@world")
            self.assertEqual(session["generation"], 2)
            self.assertEqual(create.call_args.args[2].nickname, "World")
            self.assertEqual(create.call_args.kwargs, dict(account_primary=False, dedicated=True))
            self.player["open_world_player_id"] = "new"
            with self.assertRaises(RuleError):
                players.select_world_character(*args)
            create.assert_called_once()
            body.nickname = None
            body.seasonId = "open_world"
            self.assertEqual(players.select_world_character(
                db, session, self.player, [self.player, target], body, request)["id"], "new")
            create.assert_called_once()
