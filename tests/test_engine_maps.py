"""검증된 Wheel과 서버의 맵 규칙 사이에서 유지할 동작."""

from unittest import TestCase

from app.domain.map_obstacles import field_blocked_edges, object_obstacles
from app.postgres_game_layout import calculate_world_map_positions
from app.postgres_game_maps import WORLD_UNAVAILABLE, safe_start_position
from app.rule_errors import RuleError


class MapTests(TestCase):
    def test_tower_return_and_town_start(self):
        start = dict(column=1, row=1)
        field = dict(spawn=dict(startPoint=start), cells={(2, 1), (1, 0)})
        self.assertEqual(safe_start_position(field), dict(column=2, row=1))
        field["cells"].clear()
        with self.assertRaises(RuleError) as error:
            safe_start_position(field)
        self.assertEqual(error.exception.code, WORLD_UNAVAILABLE)
        self.assertEqual(safe_start_position(dict(field, town=True)), start)

    def test_texture_override_preserves_object_origin(self):
        obj = dict(textureKey="tree", position=dict(column=3, row=1), billboardBlocksMovement=False)
        properties = dict(tree=dict(billboardBlocksMovement=True, groundFootprintColumns=2, groundFootprintRows=1))
        self.assertEqual(list(object_obstacles(obj, properties)), [(3, 1), (4, 1)])
        self.assertEqual(list(object_obstacles(obj, {})), [])

    def test_center_barrier_uses_texture_size_and_original_position_even_when_walkable(self):
        obj = dict(textureKey="tree", position=dict(column=2, row=3), billboardBlocksMovement=False,
                   groundFootprintColumns=2, groundFootprintRows=3)
        properties = dict(tree=dict(groundFootprintColumns=3, groundFootprintRows=2,
                                    position=dict(column=0, row=0)))
        self.assertEqual(field_blocked_edges([obj], properties), {frozenset({(3, 4), (3, 3)})})
        self.assertEqual(field_blocked_edges([obj, {}], {}), set())
        self.assertEqual(list(object_obstacles(obj, properties)), [])

    def test_default_origin_and_override(self):
        world = dict(meadow=dict(connections=[dict(target="town", direction="east")]),
                     town=dict(connections=[dict(target="meadow", direction="west")]))
        self.assertEqual(calculate_world_map_positions(world)["town"], (1, 0))
        self.assertEqual(calculate_world_map_positions(world, "town")["meadow"], (-1, 0))

    def test_safe_zone_uses_whole_footprint_at_board_edge(self):
        from app.domain.field_terrain import overlaps_safe_zone

        terrain = dict(columns=4, rows=4)
        spawn = dict(startPoint=dict(column=1, row=2), safeRadius=1)
        position = dict(column=3, row=3)
        self.assertTrue(overlaps_safe_zone(position, "large", terrain, spawn))
        self.assertFalse(overlaps_safe_zone(position, "medium", terrain, spawn))

    def test_waypoints_require_reverse_link_and_walkable_edges(self):
        from app.waypoints import waypoint_arrival

        source = dict(id="a", columns=4, rows=3, blocked=[])
        gate = dict(id="exit", column=3, row=1, direction="east", target="b", targetWaypointId="entry")
        reverse = dict(id="entry", column=0, row=2, direction="west", target="a", targetWaypointId="exit")
        destination = dict(id="b", columns=3, rows=4, blocked=[], connections=[reverse])
        self.assertEqual(waypoint_arrival(source, gate, destination), dict(column=0, row=2))
        destination["blocked"].append(dict(column=0, row=2))
        with self.assertRaisesRegex(ValueError, "통행"):
            waypoint_arrival(source, gate, destination)
        destination["blocked"].clear()
        reverse.update(direction="south", row=3)
        with self.assertRaisesRegex(ValueError, "반대 방향"):
            waypoint_arrival(source, gate, destination)
