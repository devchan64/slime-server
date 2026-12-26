from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from app import hunt_drops, postgres_game_hunting
from app.postgres_game_combat import loot


class SporeDropTests(TestCase):
    def setUp(self):
        self.drop = dict(coins=0, materials=[
            dict(materialId="snail-mucus", chanceBasisPoints=7000, minimum=1, maximum=1, fixedDropChance=True),
            dict(materialId="poison-cap", chanceBasisPoints=3500, minimum=1, maximum=1, fixedDropChance=True),
            dict(materialId="snail-shell", chanceBasisPoints=10000, minimum=1, maximum=1),
        ])
        policy = dict(difficultyBySpecies={"spore-snail": 2}, efficiencyBasisPointsByDifficulty={"2": [2500, 10000]})
        self.enterContext(patch.object(hunt_drops, "release", return_value=(1, {}, 2, {}, policy)))

    def test_only_shell_uses_dissection_rate(self):
        original = deepcopy(self.drop)
        for level, shell_chance in [(0, 2500), (99, 10000)]:
            result = postgres_game_hunting.adjusted(self.drop, "spore-snail", level)
            self.assertEqual([item["chanceBasisPoints"] for item in result["materials"]], [7000, 3500, shell_chance])
        self.assertEqual(self.drop, original)

    def test_combat_draws_each_material_independently(self):
        battle = dict(id="fight", drops=self.drop, dissectionLevel=0,
                      units=[dict(id="enemy", appearance="spore-snail", side="enemy", hp=0)])
        with patch("app.postgres_game_combat.secrets.randbelow", side_effect=[6999, 0, 3500, 2499, 0]):
            result = loot(battle, "WIN")
        self.assertEqual(result["materials"], [
            dict(materialId="snail-mucus", quantity=1), dict(materialId="snail-shell", quantity=1),
        ])

    def test_invalid_flag_cannot_bypass_dissection(self):
        with self.assertRaises(ValueError):
            hunt_drops.material_chance(dict(chanceBasisPoints=10000, fixedDropChance="false"), 2500)
