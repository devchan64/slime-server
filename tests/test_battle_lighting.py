from copy import deepcopy
from unittest import TestCase

from app.domain.battle_lighting import battle_lighting
from app.postgres_game_battle_view import client_field


class BattleLightingTests(TestCase):
    def setUp(self):
        self.outdoor = dict(
            ambientTint="#7285ed",
            objects=[dict(id="host", textureKey="caps")],
            terrainEffects=[
                dict(id="cap", objectId="host", kind="glow", height=58,
                     color="#fff4d9", periodMs=5100, radius=0.48, intensity=1, seed=71, version=1),
                dict(id="ground", kind="glow", position=dict(column=30, row=29)),
                dict(id="insects", kind="fireflies", position=dict(column=29, row=28)),
            ],
        )

    def test_rebinds_glow_to_each_matching_sprite_without_outdoor_coordinates(self):
        source = deepcopy(self.outdoor)
        objects = [dict(id="a", textureKey="caps"), dict(id="b", textureKey="caps"),
                   dict(id="leaf", textureKey="fern")]
        lighting = battle_lighting("lantern-wood", self.outdoor, objects)
        board = client_field(dict(objects=objects, **lighting))
        self.assertEqual(board["ambientTint"], source["ambientTint"])
        effects = board["terrainEffects"]
        self.assertEqual([e["objectId"] for e in effects], ["a", "b"])
        self.assertEqual(len({e["id"] for e in effects}), 2)
        for effect in effects:
            expected = source["terrainEffects"][0] | dict(id=effect["id"], objectId=effect["objectId"])
            self.assertEqual(effect, expected)
        self.assertEqual(self.outdoor, source)

    def test_unmatched_scenery_other_maps_and_legacy_snapshots(self):
        self.assertEqual(battle_lighting("lantern-wood", self.outdoor, []), {"ambientTint": "#7285ed"})
        self.assertEqual(battle_lighting("grove", self.outdoor, self.outdoor["objects"]), {})
        self.assertNotIn("terrainEffects", client_field({}))
        self.assertNotIn("ambientTint", client_field({}))
