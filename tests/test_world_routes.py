import os
from unittest import TestCase
from unittest.mock import patch

from app.world_routes import paths_to_exits, compare
from slime_engine.costs import BASIS_POINTS


class WorldRouteTests(TestCase):
    def setUp(self):
        self.start = (0, 0)
        self.end = (2, 0)
        self.safe = {self.start, (0, 1), (1, 1), (2, 1), self.end}
        self.field = dict(cells=self.safe | {(1, 0)}, road_buffer=self.safe, costVersion=1,
                          connections=[dict(id="gate", column=2, row=0, target="town")], view={})

    @patch("app.world_routes.waypoint_arrival", return_value=dict(column=1, row=1))
    @patch("app.world_routes.can_step", return_value=True)
    @patch("app.world_routes.step_cost", return_value=(BASIS_POINTS, 2))
    def test_compares_same_exit_and_marks_exposure(self, *_):
        fields = dict(field=self.field, town=dict(town=True, view={}))
        route, = compare(fields, set(fields), "field", self.start, "town")
        self.assertEqual(route["protected"]["steps"], 4)
        self.assertEqual(route["protected"]["exposedMaps"], [])
        self.assertEqual(route["economy"]["expectedFp"], 2)
        self.assertEqual(route["economy"]["maximumFp"], 4)
        self.assertEqual(route["economy"]["exposedMaps"], ["field"])
        self.assertEqual(compare(fields, {"field"}, "field", self.start, "town"), [])

    @patch("app.world_routes.can_step", return_value=True)
    @patch("app.world_routes.step_cost", return_value=(0, 0))
    def test_equal_cost_prefers_shorter_path_and_then_column_order(self, *_):
        paths = paths_to_exits(self.field, self.start, [(1, 1), self.start], False)
        self.assertEqual(paths[(1, 1)].cells, (self.start, (0, 1), (1, 1)))
        self.assertEqual(paths[self.start].steps, 0)
        self.assertFalse(paths_to_exits(self.field, (1, 0), [self.end], True))

    @patch("app.world_routes.waypoint_arrival", return_value=dict(column=0, row=0))
    @patch("app.world_routes.can_step", return_value=True)
    @patch("app.world_routes.step_cost", return_value=(0, 0))
    def test_protected_detours_keep_both_first_exits_over_exposed_shortcut(self, *_):
        def gate(name, x=0, y=0):
            return dict(id=name, target=name, column=x, row=y)
        junction = dict(town=True, cells={self.start}, connections=[gate("town")], view={})
        source = dict(self.field, connections=[gate("town",1), gate("west"), gate("east",2)])
        fields = dict(field=source, west=junction, east=junction, town=dict(town=True, view={}))
        options = compare(fields, set(fields), "field", self.start, "town")
        self.assertCountEqual([option["maps"] for option in options], [["west","town"],["east","town"]])
        for option in options:
            self.assertEqual(option["protected"]["firstExit"], option["maps"][0])
            self.assertEqual(option["economy"]["firstExit"], option["maps"][0])
            self.assertEqual(option["protected"]["exposedMaps"], [])

    def test_only_verified_world_mode_combines_story_regions(self):
        from app.domain import story_regions

        def visible(data):
            return {name for name in ("iseulon", "waterknot")
                    if story_regions.belongs_to_story(data, name, dedicated_story=None)}

        self.assertEqual(visible({}), {"iseulon"})
        self.assertEqual(visible(dict(characterStoryId="trace")), {"waterknot"})
        self.assertEqual(visible(dict(characterStoryId=None)), set())
        self.assertEqual(visible(dict(openWorldOnly=True)), {"iseulon"})
        self.assertEqual(visible(dict(openWorldOnly=True, characterStoryId="trace")), {"waterknot"})
        self.assertEqual(visible(dict(playMode="WORLD_STORY")), {"iseulon"})
        world = dict(openWorldOnly=True, playMode="WORLD_STORY")
        self.assertEqual(visible(world), {"iseulon", "waterknot"})
        self.assertEqual(visible(dict(world, storyRegionReview=dict(characterStoryId="trace"))), {"waterknot"})

    def test_extension_gates_are_absent_from_every_story(self):
        from app import world_fields
        from app.runtime_fields import MAP_ASSET_ROOT, loaded_fields

        if not os.environ.get(MAP_ASSET_ROOT):
            self.skipTest("외부 지도 원장 미설정")
        fields = loaded_fields()
        if not world_fields.CONNECTED.issubset(fields):
            self.skipTest("별우물 전용 지역 미설치")
        world = world_fields.for_player(fields, dict(openWorldOnly=True, playMode="WORLD_STORY"))
        clearing, ridge = world_fields.MOSS_CLEARING, world_fields.RIDGE
        for origin, target in ((clearing, ridge), (ridge, clearing)):
            gate, = [row for row in world[origin]["connections"] if row["target"] == target]
            for story in ("garam", "trace", "saenyeok", "feinn"):
                with self.subTest(story=story, origin=origin):
                    maps = world_fields.for_player(fields, dict(characterStoryId=story))
                    self.assertNotIn(world_fields.RIDGE_EXIT, maps[ridge]["cells"])
                    for view in (maps[origin], maps[origin]["view"], maps[origin][world_fields.LEGACY], maps[origin][world_fields.WORLD]):
                        self.assertNotIn(gate["id"], {row.get("id") for row in view["connections"]})
                        self.assertNotIn(target, {row["target"] for row in view["connections"]})

    def test_mist_lake_to_reedhaven_costs_on_registered_maps(self):
        from app import story_fields, world_fields
        from app.runtime_fields import MAP_ASSET_ROOT, loaded_fields
        from slime_engine.geometry import point

        if not os.environ.get(MAP_ASSET_ROOT):
            self.skipTest("외부 지도 원장 미설정")
        data = dict(openWorldOnly=True, playMode="WORLD_STORY")
        fields = world_fields.for_player(loaded_fields(), data)
        visible = {name for name in fields if story_fields.belongs_to_story(data, name)}
        gates = fields["mist-lake"]["connections"]
        start = next(point(gate) for gate in gates if gate["direction"] == "west")
        option, = compare(fields, visible, "mist-lake", start, "reedhaven")
        self.assertEqual(option["maps"], ["reed-crossing", "reedhaven"])
        self.assertFalse(option["partial"])
        for key, expected in (("protected", (72,72.8,74,[])), ("economy", (70,71.2,80,["mist-lake"]))):
            route = option[key]
            self.assertEqual((route["steps"],route["expectedFp"],route["maximumFp"],route["exposedMaps"]), expected)
            gate = next(gate for gate in gates if gate["id"] == route["firstExit"])
            self.assertEqual(point(route["firstWalk"][-1]), point(gate))
