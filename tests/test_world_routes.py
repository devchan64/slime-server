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
