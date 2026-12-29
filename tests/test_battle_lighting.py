from copy import deepcopy
from unittest import TestCase

from app.domain.battle_lighting import battle_fog, battle_lighting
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

    def test_swarms_keep_outdoor_animation_and_use_separate_battle_positions(self):
        moths = dict(id="m", kind="moths", version=2, seed=2, periodMs=4000,
                     position=dict(column=24, row=16))
        lights = dict(id="f", kind="fireflies", version=2, seed=1, periodMs=1600,
                      position=dict(column=11, row=15))
        self.outdoor["terrainEffects"].extend([moths, lights, dict(lights, id="extra")])
        objects = [
            dict(id="cap", textureKey="caps", position=dict(column=4, row=2)),
            dict(id="fern", position=dict(column=5, row=2)),
            dict(id="ivy", position=dict(column=7, row=9)),
            dict(id="wall", position=dict(column=10, row=10), blockedCells=[[10, 10]]),
        ]
        source = deepcopy(self.outdoor)
        lighting = battle_lighting("lantern-wood", self.outdoor, objects)
        effects = client_field(lighting)["terrainEffects"]
        self.assertEqual(effects[1:], [
            dict(moths, position=objects[1]["position"]),
            dict(lights, position=objects[2]["position"]),
        ])
        self.assertEqual(self.outdoor, source)
        self.assertNotIn("terrainEffects", battle_lighting("lantern-wood", source, objects[1:]))
        single = battle_lighting("lantern-wood", source, objects[:1])
        self.assertEqual(single["terrainEffects"], [effects[0], dict(moths, position=objects[0]["position"])])

    def test_fog_keeps_animation_and_clips_to_rectangular_region_window(self):
        fog = dict(id="fog", kind="fog", version=2, seed=19, radius=8,
                   intensity=0.38, periodMs=27200, position=dict(column=8, row=9))
        source = dict(terrainEffects=[
            fog,
            dict(fog, id="corner", position=dict(column=11, row=10)),
            dict(fog, id="east", position=dict(column=12, row=10)),
            dict(fog, id="south", position=dict(column=8, row=11)),
            dict(fog, id="other", kind="fireflies"),
        ])
        original = deepcopy(source)
        board = dict(columns=4, rows=2)
        cells = iter([(9, 9), (11, 11)])
        result = client_field(battle_fog(source, board, cells))
        self.assertEqual(result["terrainEffects"], [
            dict(fog, position=dict(column=0, row=0)),
            dict(fog, id="corner", position=dict(column=3, row=1)),
        ])
        self.assertEqual(source, original)
        self.assertEqual(battle_fog(source, board, []), {})
        self.assertEqual(battle_fog(source, board, [(25, 25)]), {})

    def test_moss_clearing_snapshots_only_outdoor_tint(self):
        self.outdoor["ambientTint"] = "#d0e0d2"
        lighting = battle_lighting("moss-clearing", self.outdoor, self.outdoor["objects"])
        self.assertEqual(lighting, {"ambientTint": "#d0e0d2"})
        self.outdoor["ambientTint"] = "#abcdef"
        self.assertEqual(client_field(lighting)["ambientTint"], "#d0e0d2")
        self.assertEqual(battle_lighting("moss-clearing", self.outdoor, []), {"ambientTint": "#abcdef"})
        self.assertEqual(battle_lighting("moss-clearing", {}, []), {})
