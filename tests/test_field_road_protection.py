from unittest import TestCase
from unittest.mock import patch

from app.application import battle_turn
from app.domain.field_terrain import road_buffer, large_spawn_cells
from app.postgres_game_world import refresh_spawn_version


class FieldRoadProtectionTests(TestCase):
    def test_road_and_cardinal_neighbors_protect_whole_footprint(self):
        terrain = dict(columns=5, rows=5)
        for surface in ("road", "stone-road", "dirt-road"):
            protected = road_buffer(terrain, [".....", ".....", "..p..", ".....", "....."],
                                    {".": "grass", "p": surface})
            self.assertEqual(protected, {(2, 2), (2, 1), (2, 3), (1, 2), (3, 2)})
            allowed = {(x, y) for x in range(5) for y in range(5)} - protected
            self.assertIn((1, 1), allowed)
            self.assertNotIn((1, 1), large_spawn_cells(allowed, terrain))
            self.assertIn((0, 0), large_spawn_cells(allowed, terrain))

    def test_road_suppresses_automatic_encounter_only(self):
        field = dict(slots={"m": {}}, road_buffer={(1, 0)})
        player = dict(data=dict(position=dict(column=1, row=0)))
        with patch.object(battle_turn, "eligible", return_value=True), \
             patch.object(battle_turn, "aggressive_monster", return_value=None) as select:
            battle_turn.aggro(None, player, field, {}, 0)
            select.assert_not_called()
            player["data"]["position"]["column"] = 2
            battle_turn.aggro(None, player, field, {}, 0)
            select.assert_called_once()

    def test_channel_refresh_waits_for_encounters_and_cooldowns(self):
        field = dict(name="sample", spawnVersion=2, spawn_groups=[], spawn_encounters={},
                     spawn_cells=set(), terrain={}, spawn={})
        monster = dict(state="ENGAGED", until=10)
        world = dict(spawnVersion=1, monsters=[monster])
        for state in ("ENGAGED", "RESERVED", "COOLDOWN"):
            monster["state"] = state
            self.assertFalse(refresh_spawn_version(world, field, 9))
            self.assertEqual(world["monsters"], [monster])
        self.assertTrue(refresh_spawn_version(world, field, 10))
        self.assertEqual(world, dict(spawnVersion=2, monsters=[]))
        self.assertFalse(refresh_spawn_version(world, field, 11))
