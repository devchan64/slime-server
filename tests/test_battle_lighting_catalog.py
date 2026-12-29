"""지도 원장이 연결된 환경에서만 모든 출발 지도와 전장 응답을 대조한다."""
import os
from unittest import TestCase, skipUnless

from app.domain.encounter_arenas import GUARDIAN_ARENA, MEADOW, REGION_ARENAS
from app.postgres_game_battle_view import client_field
from app.postgres_game_combat import arena
from app.runtime_fields import MAP_ASSET_ROOT, runtime_fields


@skipUnless(os.environ.get(MAP_ASSET_ROOT), "외부 지도 원장 미설정")
class BattleLightingCatalogTests(TestCase):
    def test_each_origin_preserves_lighting_including_shared_and_fixed_arenas(self):
        origins = {name: field for name, field in runtime_fields().items() if REGION_ARENAS in field}
        self.assertTrue(origins)
        for name, field in origins.items():
            candidates = {key for keys in field[REGION_ARENAS].values() for key in keys}
            with self.subTest(origin=name):
                self.assertTrue(candidates)
            for key in sorted(candidates):
                with self.subTest(origin=name, arena=key):
                    self.check_lighting(name, field["view"], client_field(arena(field, key)))
            if name == MEADOW:
                with self.subTest(origin=name, arena=GUARDIAN_ARENA):
                    fixed = arena(field, GUARDIAN_ARENA, fixed=True)
                    self.check_lighting(name, field["view"], client_field(fixed))

    def check_lighting(self, name, outdoor, board):
        self.assertEqual(board["sourceMapId"], name)
        self.assertEqual(board.get("ambientTint"), outdoor.get("ambientTint"))
        effects = board.get("terrainEffects", [])
        self.assertEqual(
            {effect["kind"] for effect in effects},
            {effect["kind"] for effect in outdoor.get("terrainEffects", [])},
        )
        hosts = {obj["id"] for obj in board["objects"]}
        for effect in effects:
            if "objectId" in effect:
                self.assertIn(effect["objectId"], hosts)
            else:
                position = effect["position"]
                self.assertIn(position["column"], range(board["columns"]))
                self.assertIn(position["row"], range(board["rows"]))
