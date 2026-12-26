import unittest
from app.world_table import load_community_map
from app.community_encounter import load_encounter
from app.domain.battle_facing import validate_visual_state
from slime_engine.facing import facing_toward, movement_facings
from slime_engine.spawn import select_battle_positions
from slime_engine.routes import make_route_finder
from slime_engine.terrain import permits_adjacent_step


def cell(x, y):
    return dict(column=x, row=y)


class GridRules(unittest.TestCase):
    def test_sample_route(self):
        surface = load_community_map('config/community-map.yaml')
        encounter = load_encounter('config/community-encounter.yaml', surface)
        start = surface['start']
        path = make_route_finder(start, surface)(encounter['position'])
        self.assertEqual(path, [cell(1, 0)])
        self.assertTrue(permits_adjacent_step(start, path[0], surface))
        self.assertEqual(movement_facings(start, path), ['column_positive'])

    def test_detour_and_reusable_search(self):
        surface = dict(columns=4, rows=3, blocked=[cell(1, 1)])
        find = make_route_finder(cell(0, 1), surface)
        self.assertEqual(find(cell(0, 1)), [])
        self.assertIsNone(find(cell(1, 1)))
        self.assertEqual(find(cell(0, 2)), [cell(0, 2)])
        self.assertEqual(find(cell(2, 1)), [cell(0, 0), cell(1, 0), cell(2, 0), cell(2, 1)])
        self.assertIsNone(make_route_finder(cell(0, 1), surface, max_steps=3)(cell(2, 1)))
        self.assertIsNone(make_route_finder(cell(0, 1), surface,
                          can_step=lambda a,b: b['column'] == 0)(cell(2, 1)))

    def test_facing_and_validation(self):
        self.assertEqual(facing_toward(cell(1, 1), cell(0, 0)), 'column_negative')
        self.assertEqual(facing_toward(cell(1, 1), cell(1, 1), 'row_negative'), 'row_negative')
        with self.assertRaises(ValueError):
            movement_facings(cell(0, 0), [cell(1, 1)])
        with self.assertRaises(ValueError):
            validate_visual_state(dict(visualVersion=1, units=[{}]))

    def test_disjoint_spawns_and_copy(self):
        field = dict(allySpawns=[cell(0, 0), cell(0, 1)], enemySpawns=[cell(1, 1)])
        selected = select_battle_positions(field, 2, 1)
        self.assertCountEqual(selected['ally'], field['allySpawns'])
        selected['enemy'][0]['row'] = 0
        self.assertEqual(field['enemySpawns'], [cell(1, 1)])
        with self.assertRaises(ValueError):
            select_battle_positions(field, 3, 1)
        with self.assertRaises(ValueError):
            select_battle_positions(dict(field, enemySpawns=[cell(0, 1)]), 1, 1)
