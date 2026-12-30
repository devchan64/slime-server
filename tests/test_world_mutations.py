from collections import Counter
from unittest import TestCase
from unittest.mock import patch

from app import world_mutation_spawn
from app.domain import world_mutations as mutations
from app.field_monster_view import project_field_monster


class WorldMutationTests(TestCase):
    def test_full_roll_table_never_rerolls_ineligible_traits(self):
        for movable in (True, False):
            for absorb in (True, False):
                counts = Counter(mutations.choose(n, movable=movable, can_absorb=absorb) for n in range(100))
                self.assertEqual(counts["harden"], 5)
                self.assertEqual(counts["elastic"], 4 if movable else 0)
                self.assertEqual(counts["absorb"], 3 if absorb else 0)
                self.assertEqual(counts[None], 95 - 4 * movable - 3 * absorb)

    def test_spawn_and_projection_are_separate(self):
        world = dict(worldId="main")
        field = dict(name="meadow", slots=dict(m=dict(encounter=dict(speciesId="sample"))),
                     species=dict(sample=dict(hp=40, body=5, supportLevel=2, attackPercent=100)))
        monster = dict(id="m", state="AVAILABLE")
        with patch("app.world_mutation_spawn.randbelow", side_effect=[88, 96, 97, 99, 0]) as draw:
            world_mutation_spawn.assign({}, field, monster)
            world_mutation_spawn.assign(world, field, dict(id="meadow-strong", monsterInstanceId="boss"))
            draw.assert_not_called()
            for index, expected in enumerate(("harden", "elastic", "absorb", None, None)):
                monster["monsterInstanceId"] = str(index)
                world_mutation_spawn.assign(world, field, monster)
                self.assertEqual(monster.get("worldMutation"), expected)
                for _ in range(3):
                    world_mutation_spawn.assign(world, field, monster)
                    self.assertEqual(project_field_monster(monster).get("worldMutation"), expected)
                if expected == "absorb":
                    field["species"]["sample"]["hp"] = 9
            self.assertEqual(draw.call_count, 5)
        battle = dict(units=[dict(worldMutation="harden", mutationTriggered=True)] * 2)
        mutations.count_battle(world, battle)
        mutations.count_battle(world, battle)
        mutations.count_battle(world, dict(units=[dict(worldMutation="elastic")]))
        self.assertEqual(world["mutationMetricsV1"], dict(generated=5, mutated=3, battles=2, activations=1))

    def test_hardening_after_draw(self):
        for damage, expected in ((1, 1), (2, 1), (6, 5), (9, 7), (10, 7)):
            target = dict(worldMutation="harden")
            self.assertEqual(mutations.hardened_damage(target, damage), expected)
            self.assertEqual(mutations.direct_damage(target, 0), 0)
            self.assertNotIn("hardeningSpent", target)
            self.assertEqual(mutations.direct_damage(target, damage), expected)
            self.assertTrue(target["hardeningSpent"])
            self.assertEqual(mutations.direct_damage(target, 10), 10)

    def test_elastic_and_absorption_limits(self):
        elastic = dict(worldMutation="elastic")
        self.assertEqual([mutations.push_steps(elastic, n) for n in range(4)], [0, 0, 1, 2])
        actor = dict(worldMutation="absorb", hp=30, maxHp=40)
        for turn, loss, expected in ((1, 0, 30), (1, 2000, 30), (2, 399, 30), (3, 2000, 34),
                                     (4, 2000, 38), (5, 2000, 40)):
            mutations.absorb(actor, turn, loss)
            self.assertEqual(actor["hp"], expected)
