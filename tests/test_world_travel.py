"""월드 통행 권한과 복귀 좌표는 스토리 보상·진행도를 변경하지 않는다."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from app.application import travel, world_entry
from app.postgres_game_maps import unlocked_destination
from app.rule_errors import RuleError


class WorldTravelTests(TestCase):
    def setUp(self):
        self.data = dict(openWorldOnly=True, playMode="WORLD_STORY", lastMapId="sample",
                         lastPosition=dict(column=4, row=3))
        self.field = dict(name="sample", cells={(4, 3), (3, 3), (1, 1), (1, 2)}, town=True,
                          terrain=dict(columns=6, rows=5), edges=set(),
                          spawn=dict(startPoint=dict(column=1, row=1)))

    def test_story_return_uses_selected_origin_and_preserves_authorized_maps(self):
        from app import story_fields

        db = Mock()
        player = dict(channel="sample", data={})
        db.execute.return_value.fetchone.return_value = dict(map_definition_id="meadow")
        fields = {name:self.field for name in ("waterknot", "hill", "lake")}
        self.assertIsNone(world_entry.story_return_start(db, player, fields))
        player["data"] = self.data
        self.assertIsNone(world_entry.story_return_start(db, player, fields))
        player["data"] = dict(characterStoryId="trace")
        self.assertEqual(world_entry.story_return_start(db, player, fields), ("waterknot", dict(column=1, row=1)))
        for story, name in (("saenyeok", "hill"), ("feinn", "lake")):
            player["data"] = dict(characterStoryId=story)
            place = {world_entry.field_story.MAP:name, "column":4, "row":3}
            pack = {story_fields.PLACES:[place], story_fields.FIELDS:{name:{}}}
            with patch.object(story_fields, "packs", return_value={story:pack}):
                self.assertEqual(world_entry.story_return_start(db, player, fields), (name, dict(column=4, row=3)))
                with self.assertRaises(RuleError):
                    world_entry.story_return_start(db, player, {})

    def test_free_visit_is_not_a_citizenship_or_permit_purchase(self):
        player = dict(id="owner", data=self.data)
        self.assertTrue(travel.admitted(player, "sample", 1, {}))
        self.assertNotIn("citizenships", self.data)
        with self.assertRaises(RuleError):
            travel.guard_quote({}, self.data, "gate", 1)
        for data in ({}, dict(openWorldOnly=True), dict(playMode="WORLD_STORY")):
            self.assertFalse(travel.admitted(dict(id="other", data=data), "sample", 1, {}))

    def test_world_ignores_story_progress_but_not_private_story_boundaries(self):
        with patch("app.story_fields.owner", return_value=None):
            self.assertTrue(unlocked_destination(self.data, "sample"))
            self.assertFalse(unlocked_destination({}, "sample"))
        with patch("app.story_fields.owner", return_value="other"):
            self.assertFalse(unlocked_destination(self.data, "sample"))

    def test_resume_only_uses_valid_same_map_position(self):
        start = self.field["spawn"]["startPoint"]
        self.data.update(initialSpawnPending=True, position=start)
        self.assertEqual(world_entry.lobby_position(self.data, self.field), start)
        self.assertEqual(world_entry.lobby_position(self.data, self.field), self.data["lastPosition"])
        self.assertEqual(world_entry.lobby_position(dict(self.data, lastMapId="other"), self.field), start)
        self.assertEqual(world_entry.lobby_position(dict(self.data, openWorldOnly=False), self.field), start)
        self.field["cells"].remove((4, 3))
        self.assertEqual(world_entry.lobby_position(self.data, self.field), start)

    def test_story_town_recovery_only_for_stranded_garam_player(self):
        # 건물이 옛 입구 위로 옮겨진 경우다. 문턱에서 나갈 길이 남았으면 이동시키지 않는다.
        stranded = dict(mode="FIELD", lastMapId="sample", characterStoryId="garam",
                        position=dict(column=5, row=0), lastPosition=dict(column=4, row=3))
        self.assertTrue(world_entry.stranded_garam_town(stranded, self.field))
        self.assertEqual(world_entry.world_return(stranded, self.field, in_field=True), stranded["lastPosition"])
        self.assertFalse(world_entry.stranded_garam_town(stranded, dict(self.field, town=False)))
        for change in (
            dict(mode="IN_BATTLE"), dict(mode="RESERVED"), dict(mode="AWAY"), dict(openWorldOnly=True),
            dict(initialSpawnPending=True), dict(lastMapId="elsewhere"), dict(storyRegionReview={}),
            dict(characterStoryId="trace"), dict(fieldRestStartedAt=1), dict(partyId="party"),
            dict(position=dict(column=4, row=3)), dict(position=dict(column=2, row=3)),
            dict(position=dict(column=-1, row=0)), dict(position=None),
        ):
            with self.subTest(change=change):
                self.assertFalse(world_entry.stranded_garam_town(dict(stranded, **change), self.field))

    def test_field_return_rejects_isolated_and_malformed_cells(self):
        saved = self.data["lastPosition"]
        start = self.field["spawn"]["startPoint"]
        for position in (None, dict(column=True, row=1), dict(column=[], row=3), dict(column=99, row=2)):
            self.data.update(position=position)
            self.assertEqual(world_entry.world_return(self.data, self.field, in_field=True), saved)
        self.data.update(position=saved)
        self.field["edges"].add(frozenset(((4, 3), (3, 3))))
        self.assertEqual(world_entry.world_return(self.data, self.field, in_field=True), start)
        self.field["cells"].remove((1, 2))
        self.data.update(initialSpawnPending=True)
        with self.assertRaises(RuleError):
            world_entry.lobby_position(self.data, self.field)
        self.assertTrue(self.data["initialSpawnPending"])

    def test_first_world_entry_uses_updated_spawn_without_moving_story_players(self):
        old = self.data["lastPosition"]
        self.data.update(initialSpawnPending=True, position=old)
        story = dict(self.data, openWorldOnly=False)
        self.assertEqual(world_entry.lobby_position(self.data, self.field), self.field["spawn"]["startPoint"])
        self.assertEqual(world_entry.lobby_position(story, self.field), old)

    def test_preparing_blocks_entry_before_daily_grants(self):
        self.data.update(version=1)
        with patch("app.costume_policy.policy", return_value=({"serviceStatus": "PREPARING"}, {})):
            with self.assertRaises(RuleError) as denial:
                world_entry.transition(None, dict(data=self.data, active=False), world_entry.ENTER_WORLD,
                                       SimpleNamespace(expectedVersion=1), {}, 1)
        self.assertEqual(denial.exception.status, 403)
        self.assertNotIn("fp", self.data)
