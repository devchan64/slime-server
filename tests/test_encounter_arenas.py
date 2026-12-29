from unittest import TestCase
from unittest.mock import patch

from app import postgres_game_story as story
from app.domain import encounter_arenas as arenas
from app.rule_errors import RuleError


class RegionSelection(TestCase):
    def setUp(self):
        self.regions = dict(rows=["ng.", "ssg"], regions={
            "n": dict(battlefields=["n1", "n2"]),
            "s": dict(battlefields=["s1", "s2"]),
            "g": dict(battlefields=["g1", "g2"]),
        })
        self.keys = ["n1", "n2", "s1", "s2", "g1", "g2"]
        self.field = dict(name="meadow", arenas=self.keys, region_arenas=self.load())

    def load(self):
        return arenas.region_candidates_for_map(arenas.MEADOW, dict(mapRegions=dict(meadow=self.regions)),
                                        dict(columns=3, rows=2), self.keys, {(0, 0), (1, 0), (0, 1)})

    def test_roaming_uses_current_monster_cell_across_border(self):
        monster = dict(id="slime", movement=dict(origin=dict(column=0, row=0)))
        for column, row, pair in [(0, 0, ("n1", "n2")), (1, 0, ("g1", "g2")), (1, 1, ("s1", "s2"))]:
            monster.update(position=dict(column=column, row=row))
            self.assertEqual(arenas.encounter_candidates(self.field, monster), pair)
        self.assertEqual(arenas.encounter_candidates(dict(arenas=self.keys), monster), self.keys)

    def test_grove_uses_its_own_regions_even_for_strong_monsters(self):
        catalog = dict(mapRegions=dict(grove=self.regions, meadow={}))
        cells = arenas.region_candidates_for_map("grove", catalog, dict(columns=3, rows=2),
                                                self.keys, {(0, 0), (1, 0), (0, 1)})
        field = dict(name="grove", region_arenas=cells)
        for column, row, expected in [(0, 0, ("n1", "n2")), (1, 0, ("g1", "g2")), (0, 1, ("s1", "s2"))]:
            monster = dict(id="grove-strong", position=dict(column=column, row=row))
            self.assertEqual(arenas.encounter_candidates(field, monster), expected)

    def test_lake_border_follows_roaming_and_excludes_water(self):
        regions = dict(rows=["wgs."], regions={
            "w": dict(battlefields=["wood-a", "wood-b"]),
            "g": dict(battlefields=["path-a", "path-b"]),
            "s": dict(battlefields=["shore-a", "shore-b"]),
        })
        keys = ["wood-a", "wood-b", "path-a", "path-b", "shore-a", "shore-b"]
        catalog = dict(mapRegions={"mist-lake": regions})
        cells = arenas.region_candidates_for_map("mist-lake", catalog, dict(columns=4, rows=1),
                                                keys, {(0, 0), (1, 0), (2, 0)})
        field = dict(name="mist-lake", region_arenas=cells)
        monster = dict(id="crab", movement=dict(origin=dict(column=0, row=0)))
        for column, pair in enumerate([("wood-a", "wood-b"), ("path-a", "path-b"),
                                       ("shore-a", "shore-b"), ()]):
            monster.update(position=dict(column=column, row=0))
            self.assertEqual(arenas.encounter_candidates(field, monster), pair)

    def test_hills_roaming_crosses_the_roadside_boundary(self):
        regions = dict(rows=["gpp"], regions={
            "g": dict(battlefields=["hill-a", "hill-b"]),
            "p": dict(battlefields=["road-a", "road-b"]),
        })
        catalog = dict(mapRegions={"wind-hills": regions})
        cells = arenas.region_candidates_for_map(
            "wind-hills", catalog, dict(columns=3, rows=1),
            ["hill-a", "hill-b", "road-a", "road-b"], {(0, 0), (1, 0), (2, 0)})
        field = dict(name="wind-hills", region_arenas=cells)
        monster = dict(id="slime", movement=dict(origin=dict(column=1, row=0)))
        for x, pair in [(1, ("road-a", "road-b")), (0, ("hill-a", "hill-b")), (2, ("road-a", "road-b"))]:
            monster.update(position=dict(column=x, row=0))
            self.assertEqual(arenas.encounter_candidates(field, monster), pair)

    def test_catalog_enables_new_maps_without_changing_unregistered_maps(self):
        terrain = dict(columns=3, rows=2)
        walkable = {(0, 0), (1, 0)}
        for catalog in ({}, dict(mapRegions={}), dict(mapRegions=dict(other=self.regions))):
            self.assertIsNone(arenas.region_candidates_for_map("sample", catalog, terrain, self.keys, walkable))
        catalog = dict(mapRegions=dict(sample=self.regions))
        cells = arenas.region_candidates_for_map("sample", catalog, terrain, self.keys, walkable)
        self.assertEqual(cells[1, 0], ("g1", "g2"))
        with self.assertRaises(ValueError):
            arenas.region_candidates_for_map("sample", catalog, terrain, self.keys, {(2, 0)})

    def test_fixed_monster_precedes_region(self):
        monster = dict(id="meadow-strong", position=dict(column=1, row=0))
        self.assertEqual(arenas.encounter_candidates(self.field, monster), ("meadow-guardian-ring",))

    def test_bad_position_never_expands_to_map_pool(self):
        for pos in (None, {}, dict(column=True, row=0), dict(column=2, row=0), dict(column=-1, row=0)):
            self.assertEqual(arenas.encounter_candidates(self.field, dict(id="slime", position=pos)), ())

    def test_invalid_region_tables_are_rejected(self):
        for rows in (["ng."], ["ng.", "xsg"], ["ng.", ".sg"]):
            self.regions["rows"] = rows
            with self.assertRaises(ValueError):
                self.load()
        self.regions["rows"] = ["ng.", "ssg"]
        for pair in (["n1"], ["n1", "n1"], ["n1", "other"]):
            self.regions["regions"]["n"]["battlefields"] = pair
            with self.assertRaises(ValueError):
                self.load()

    def test_story_uses_leader_only_without_fixed_arena(self):
        with patch.object(story, "arena") as build:
            story.story_battlefield(self.field, {}, dict(column=0, row=1))
            self.assertIn(build.call_args.args[1], ("s1", "s2"))
            story.story_battlefield(self.field, dict(mapId="meadow", battlefieldId="n2"), dict(column=0, row=1))
            build.assert_called_with(self.field, "n2", fixed=True)
            with self.assertRaises(RuleError):
                story.story_battlefield(self.field, {})
