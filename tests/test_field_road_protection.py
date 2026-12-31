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

    def test_route_origin_reports_road_protection_even_without_a_route(self):
        """길이 없어도 출발 칸을 판정한다. 출발 안전지대는 도로 보호와 별개다."""
        from types import SimpleNamespace
        from app import postgres_game_entry as entry
        from app.application import world_navigation
        from app.domain import game_states

        terrain = dict(columns=5, rows=5)
        buffer = road_buffer(terrain, [".....", ".....", "..p..", ".....", "....."],
                             {".": "grass", "p": "road"})
        spawn = dict(startPoint=dict(column=0, row=0), safeRadius=0)
        outdoor = dict(road_buffer=buffer, connections=[], spawn=spawn,
                       slots={"m": dict(group=dict(aggroRange=4))})
        town = dict(town=True, connections=[], slots={})
        monster = dict(id="m", state=game_states.MONSTER_AVAILABLE, monsterInstanceId="one",
                       disposition=game_states.MONSTER_AGGRESSIVE, position=dict(column=1, row=0))
        cases = [
            (town, (1, 1), True, False),
            (outdoor, (2, 2), True, False),
            (outdoor, (2, 1), True, False),
            (outdoor, (1, 1), False, True),
            (outdoor, (0, 0), False, False),
        ]
        for field, cell, protected, attacked in cases:
            fields = dict(origin=field, destination=town)
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(fields=fields)))
            data = dict(mode=game_states.PLAYER_FIELD, position=dict(column=cell[0], row=cell[1]),
                        hp=10, attributes=dict(body=1))
            player = dict(data=data)
            with (self.subTest(cell=cell, protected=protected),
                  patch.object(entry, "connect"), patch.object(entry, "lock_session"),
                  patch.object(entry, "selected_roster", return_value=(None, player, None)),
                  patch.object(world_navigation, "route_origin", return_value=("origin", cell)),
                  patch.object(entry.world_fields, "for_player", return_value=fields),
                  patch.object(entry.story_fields, "belongs_to_story", return_value=True),
                  patch.object(battle_turn, "engage") as engage):
                reply = entry.world_route(request, "destination", "token")
                self.assertEqual(reply["options"], [])
                self.assertIs(reply["originProtected"], protected)
                battle_turn.aggro(None, player, field, dict(monsters=[monster]), 0)
                self.assertEqual(engage.called, attacked)
