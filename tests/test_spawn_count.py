from copy import deepcopy
from random import Random
from unittest import TestCase
from unittest.mock import patch

from app.application.battle_turn import respawn
from app.domain.spawn_count import roll_spawn_count, spawn_bounds, spawned_enemy_count
from app.field_monster_view import project_field_monster
from app.postgres_game_world import create_monsters, validate_spawn_capacity


class SpawnCountTests(TestCase):
    def test_seeded_simulation_uses_the_same_bounds_without_live_draws(self):
        entry = dict(enemyCount=2, minEnemyCount=1, maxEnemyCount=3)
        with patch("app.domain.spawn_count.randint") as live:
            samples = [roll_spawn_count(entry, rng=Random(seed)) for seed in range(30)]
            self.assertEqual(samples, [Random(seed).randint(1, 3) for seed in range(30)])
            self.assertEqual(set(samples), {1, 2, 3})
            live.assert_not_called()

    def test_bounds_and_old_saves(self):
        old = dict(enemyCount=3)
        self.assertEqual(roll_spawn_count(old), 3)
        updated = dict(old, minEnemyCount=1, maxEnemyCount=2)
        self.assertEqual(spawned_enemy_count({}, updated), 3)
        self.assertEqual(spawned_enemy_count(dict(enemyCount=4), updated), 4)
        for minimum, maximum in [(0, 1), (2, 1), (True, 2), (1, 1.5), (1, None)]:
            with self.assertRaises(ValueError):
                spawn_bounds(dict(old, minEnemyCount=minimum, maxEnemyCount=maximum))
        with self.assertRaises(ValueError):
            spawn_bounds(dict(old, maxEnemyCount=2))

    def test_roll_once_per_instance_even_if_respawn_is_blocked(self):
        encounter = dict(sizeClass="small", enemyCount=2, minEnemyCount=1, maxEnemyCount=2)
        cell = dict(column=2, row=2)
        group = dict(id="sample", kind="sample", movement={}, disposition="PASSIVE",
                     placement=dict(type="FIXED", positions=[cell]))
        field = dict(terrain=dict(columns=4, rows=4), cells={(2, 2)}, slots={},
                     spawn=dict(startPoint=dict(column=0, row=0), safeRadius=0))
        with patch("app.domain.spawn_count.randint", side_effect=[1, 2]) as draw:
            monsters = create_monsters("test", [group], dict(sample=encounter), field["terrain"],
                                       field["spawn"], field["cells"], slots=field["slots"])
            monster = monsters[0]
            prior = monster["monsterInstanceId"]
            draw.assert_called_once_with(1, 2)
            self.assertEqual(spawned_enemy_count(monster, encounter), 1)
            self.assertNotIn("enemyCount", project_field_monster(monster))
            monster.update(state="COOLDOWN", soloRespawn=True, until=1)
            world = dict(monsters=monsters)
            monsters.append(dict(position=cell))
            before = deepcopy(monster)
            self.assertFalse(respawn(world, field, 1))
            self.assertEqual(before, monster)
            monsters.pop()
            self.assertTrue(respawn(world, field, 2))
            self.assertEqual(draw.call_count, 2)
            self.assertNotEqual(prior, monster["monsterInstanceId"])
            self.assertEqual(monster["enemyCount"], 2)

    def test_overlapping_large_spawn_points_fail_even_with_enough_anchors(self):
        board = dict(columns=5, rows=3, blocked=[], allySpawns=[dict(column=0, row=0)],
                     enemySpawns=[dict(column=x, row=0) for x in (2, 3)])
        validate_spawn_capacity(board, 1, "large", 1)
        with self.assertRaises(ValueError):
            validate_spawn_capacity(board, 1, "large", 2)
