"""검증된 Wheel과 서버의 맵 규칙 사이에서 유지할 동작."""

from unittest import TestCase

from app.domain.map_obstacles import object_obstacles
from app.postgres_game_layout import calculate_world_map_positions


class MapTests(TestCase):
    def test_texture_override_preserves_object_origin(self):
        obj = dict(textureKey="tree", position=dict(column=3, row=1), billboardBlocksMovement=False)
        properties = dict(tree=dict(billboardBlocksMovement=True, groundFootprintColumns=2, groundFootprintRows=1))
        self.assertEqual(list(object_obstacles(obj, properties)), [(3, 1), (4, 1)])
        self.assertEqual(list(object_obstacles(obj, {})), [])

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
