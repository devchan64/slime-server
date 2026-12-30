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

    def test_world_staff_requires_zero_integer_price_and_exclusive_supply(self):
        from app.application import world_equipment

        staff = dict(name="연습용 스태프", englishName="Training staff", description="훈련용",
                     slot="main_hand", category="staff", version=1, weightG=500, maxDurability=20,
                     referencePriceP=0, statBonus=dict(attackFlat=0, defenseFlat=0))
        rules = dict(craft={}, worldStarterEquipment={"training-staff": staff})
        with patch.object(world_equipment, "catalog", return_value=rules):
            self.assertEqual(world_equipment.definition(), staff)
            for price in (False, 0.0, None, 1, -1):
                with self.subTest(price=price), patch.dict(staff, referencePriceP=price):
                    self.assertIsNone(world_equipment.definition())
            rules["craft"]["training-staff"] = staff
            self.assertIsNone(world_equipment.definition())

    def test_staff_candidate_check_never_changes_published_rules(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import yaml
        from app.check_world_staff import check_registration

        rules = dict(craft={}, worldStarterEquipment={})
        staff = dict(name="연습용 스태프", englishName="Training staff", description="훈련용",
                     slot="main_hand", category="staff", version=1, weightG=500, maxDurability=20,
                     referencePriceP=0, statBonus=dict(attackFlat=0, defenseFlat=0))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "candidate.yaml"
            candidate = yaml.safe_dump({"training-staff": staff})
            path.write_text(candidate, encoding="utf-8")
            self.assertEqual(check_registration(rules, path), staff)
            self.assertEqual(rules["worldStarterEquipment"], {})
            with self.assertRaises(ValueError):
                check_registration(rules)
            with self.assertRaises(ValueError):
                check_registration(dict(rules, traceStarterEquipment={"training-staff": staff}), path)
            path.write_text(candidate + candidate, encoding="utf-8")
            with self.assertRaises(ValueError):
                check_registration(rules, path)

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
        self.assertTrue(status["qualified"])
        self.assertTrue(status["unlocked"])
        self.assertEqual(status["worldStartingPoints"], dict(cp=3, sp=3))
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

    def test_creation_without_story_and_binds_one_slot(self):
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
        target = dict(id="new", data=dict(openWorldOnly=True, worldId="main", worldSeasonId="initial",
                                         worldSeasonStartsAt=313200, worldSeasonPolicyVersion=1), active=False)
        args = db, session, self.player, [self.player], body, request
        with patch.object(costumes, "policy", return_value=(self.series, {})), \
                patch.object(players, "database_time", return_value=313200), \
                patch.object(world_entry, "create", return_value=target) as create:
            self.data["garamPlayback"]["completedScenes"].clear()
            self.assertEqual(players.select_world_character(*args)["season_id"], "@world")
            self.assertEqual(session["generation"], 2)
            self.assertEqual(create.call_args.args[2].nickname, "World")
            self.assertEqual(create.call_args.kwargs, dict(account_primary=False, dedicated=True))
            self.assertEqual(create.call_args.args[2].starting_points, dict(cp=3, sp=3))
            self.player["open_world_player_id"] = "new"
            with self.assertRaises(RuleError):
                players.select_world_character(*args)
            create.assert_called_once()
            body.nickname = None
            body.seasonId = "open_world"
            with patch.dict(self.series, worldSeasonId="next"), patch.object(players.world_equipment, "definition", return_value=None):
                status = players.roster_access(target)
                self.assertTrue(status["transitionPending"] and status["equipmentPending"])
                self.assertFalse(status["unlocked"])
                with self.assertRaises(RuleError) as rejected:
                    players.select_world_character(db, session, self.player, [self.player, target], body, request)
                self.assertEqual(rejected.exception.code, "WORLD_SEASON_CLOSED")
                self.assertEqual(session["generation"], 2)
            # 같은 시즌 ID를 다시 사용해도 저장 당시의 일정과 정책이 일치해야 한다.
            for change in (dict(worldSeasonStartsAt=918000), dict(worldSeasonPolicyVersion=2),
                           dict(worldSeasonStartsAt=None), dict(worldSeasonPolicyVersion=True)):
                with self.subTest(change=change), patch.dict(target["data"], change), patch.object(
                        players.world_equipment, "definition", return_value={"version": 1}):
                    status = players.roster_access(target)
                    self.assertFalse(status["unlocked"])
                    self.assertTrue(status["transitionPending"])
                    self.assertFalse(status["equipmentPending"])
                    with self.assertRaises(RuleError) as rejected:
                        players.select_world_character(db, session, self.player, [self.player, target], body, request)
                    self.assertEqual(rejected.exception.code, "WORLD_SEASON_CLOSED")
                    self.assertEqual(session["generation"], 2)
            self.assertTrue(players.roster_access(target)["unlocked"])
            self.assertEqual(players.select_world_character(
                db, session, self.player, [self.player, target], body, request)["id"], "new")
            create.assert_called_once()

    def test_all_world_characters_can_start_without_playback(self):
        self.series["serviceStatus"] = "OPEN"
        for name in ("initial", "trace", "saenyeok", "feinn"):
            self.data = dict(achievementSeasonId=name)
            self.player["data"] = self.data
            status = self.view()
            self.assertTrue(status["unlocked"])
            self.assertEqual(status["worldStartingPoints"], dict(cp=3, sp=3))

    def test_creation_notice_does_not_gate_existing_characters_or_read_inactive_gear(self):
        from app import postgres_game_players as players
        from app.domain import world_season

        start = 313200
        owner = dict(open_world_player_id=None)
        with patch.object(costumes, "policy", return_value=(self.series, {})), patch.object(
                players, "database_time") as clock, patch.object(players.world_equipment, "definition") as gear:
            self.assertIsNone(players.world_creation_status(None, owner))
            self.series.update(serviceStatus="OPEN")
            self.assertIsNone(players.world_creation_status(None, dict(open_world_player_id="bound")))
            clock.assert_not_called()
            clock.return_value = start
            self.assertFalse(players.world_creation_status(None, owner)["seasonActive"])
            self.series.update(worldSeasonStartsAt=start, worldSeasonPolicyVersion=1)
            for clock.return_value in (start-1, start+world_season.DURATION):
                self.assertFalse(players.world_creation_status(None, owner)["seasonActive"])
            gear.assert_not_called()
            clock.return_value = start
            gear.return_value = None
            self.assertEqual(players.world_creation_status(None, owner), dict(seasonActive=True, equipmentReady=False))
            gear.return_value = dict(version=1)
            self.assertEqual(players.world_creation_status(None, owner), dict(seasonActive=True, equipmentReady=True))

    def test_cumulative_points(self):
        from app.application.world_points import points
        for total, boundaries in ((413, (69, 252, 413)), (10, (4, 7, 10))):
            for count in range(total+1):
                early, middle, final = (int(count >= n) for n in boundaries)
                self.assertEqual(points(count, total, garam=total == 413),
                                 dict(cp=3+early+final, sp=3+middle+final))

    def test_story_profile_is_unchanged_by_world_bonus(self):
        from app.application import world_entry
        from copy import deepcopy
        original = world_entry.initial()
        before = deepcopy(original)
        with patch.object(world_entry, "initial", return_value=original), patch.object(
                world_entry, "safe_start_position", return_value={}):
            fields = dict(iseulon={})
            for points in (dict(cp=3, sp=3), dict(cp=4, sp=3), dict(cp=4, sp=4), dict(cp=5, sp=5)):
                profile = world_entry.world_profile(fields, points)
                self.assertEqual((profile["cp"], profile["sp"]), (points["cp"], points["sp"]))
                self.assertEqual(original, before)

    def test_roster_and_creation_use_only_selected_story_progress(self):
        """다른 스토리가 완결된 계정에서도 선택한 저장본의 단계만 생성 요청에 전달한다."""
        from copy import deepcopy
        from types import SimpleNamespace
        from unittest.mock import Mock
        from app import field_story, postgres_game_players as players, trace_story
        from app.application import world_entry
        from app.domain import story_regions

        start = 313200
        self.series.update(serviceStatus="OPEN", worldSeasonStartsAt=start, worldSeasonPolicyVersion=1)
        self.series["seasons"]["initial"].update(sceneCount=413, episodes=[dict(id="all", end=413, ko="전체", en="All")])
        scenes = costumes.required_scenes("sample", 413)
        path = list(scenes[:10])
        book = dict(revision="sample", routes=[dict(choices=[], scenes=path)], scenes={key:{} for key in path})
        self.enterContext(patch.object(costumes, "policy", return_value=(self.series, {})))
        self.enterContext(patch.object(players, "database_time", return_value=start))
        self.enterContext(patch.object(field_story, "release", return_value=book))
        self.enterContext(patch.object(trace_story, "route", return_value=path))
        self.enterContext(patch.object(trace_story, "release", return_value=book["scenes"]))
        create = self.enterContext(patch.object(world_entry, "create"))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(fields={})))
        db = Mock()
        db.execute.return_value.rowcount = 1

        def saved_story(season, stage):
            if season == "initial":
                count = (0, 69, 252, 413)[stage]
                return dict(achievementSeasonId=season, garamPlayback=dict(completedScenes=list(scenes[:count])))
            data = dict(achievementSeasonId=season, characterStoryId=season)
            index = (0, 4, 7, 10)[stage]
            if season == story_regions.TRACE:
                progress = {trace_story.SCENE:path[index] if index < len(path) else None, trace_story.ENDING:path[-1]}
                data[trace_story.PROGRESS] = progress
            else:
                data[field_story.PROGRESS] = {season:dict(revision="sample", choices=[], index=index)}
            return data

        expected = (dict(cp=3, sp=3), dict(cp=4, sp=3), dict(cp=4, sp=4), dict(cp=5, sp=5))
        for season in ("initial", *story_regions.EXTRA_STORIES):
            for stage, points in enumerate(expected):
                with self.subTest(season=season, stage=stage):
                    owner_stage = stage if season == "initial" else 3
                    owner = dict(id="sample", active=False, open_world_player_id=None,
                                 data=saved_story("initial", owner_stage))
                    rows = [owner]
                    if season != "initial":
                        rows.append(dict(id=season, data=saved_story(season, stage)))
                    source = rows[-1]
                    original = deepcopy(source["data"])
                    status = players.roster_access(source)
                    self.assertTrue(status["unlocked"])
                    self.assertEqual(status["worldStartingPoints"], points)
                    body = players.Selection(mode="WORLD_STORY", seasonId=season, nickname="World",
                                             fromPlayerId="sample", generation=1)
                    session = dict(user_id="sample", generation=1)
                    create.return_value = dict(id="new", data=dict(openWorldOnly=True), active=False)
                    create.reset_mock()
                    players.select_world_character(db, session, owner, rows, body, request)
                    create.assert_called_once()
                    creation = create.call_args.args[2]
                    self.assertEqual((creation.source_story, creation.starting_points), (season, points))
                    self.assertEqual(source["data"], original)
