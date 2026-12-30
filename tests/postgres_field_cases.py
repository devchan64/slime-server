from unittest import TestCase
from unittest.mock import patch

from app.postgres_game_field import can_step, charge
from app.rule_errors import RuleError


class FieldSteps(TestCase):
    def setUp(self):
        self.start = dict(column=0, row=0)
        self.end = dict(column=1, row=0)
        self.field = dict(terrain=dict(columns=3, rows=2, terrainMovementVersion=2,
                                       elevations=[[0, 1, 2], [0, 0, 0]]),
                          cells={(1, 0), (2, 0), (1, 1)}, edges=set(),
                          tiles=["ddd", "ddd"], codes={"d": "dew"}, costVersion=1,
                          costs={"dew": dict(baseCost=1, extraCost=1, extraChanceBasisPoints=1000)})

    def test_step(self):
        self.assertTrue(can_step(self.field, self.start, self.end))
        self.assertFalse(can_step(self.field, self.start, dict(column=1, row=1)))
        self.assertFalse(can_step(self.field, self.start, dict(column=0, row=1)))
        self.field["edges"].add(frozenset(((0, 0), (1, 0))))
        self.assertFalse(can_step(self.field, self.start, self.end))
        self.field["edges"].clear()
        self.field["terrain"]["elevations"][0][1] = 2
        self.assertFalse(can_step(self.field, self.start, self.end))

    def test_bridge(self):
        self.field["terrain"]["bridges"] = [dict(start=self.start, end=dict(column=2, row=0), elevation=1)]
        self.assertTrue(can_step(self.field, self.start, self.end))
        self.assertFalse(can_step(self.field, self.end, dict(column=1, row=1)))

    def test_bridge_metadata_keeps_the_road_cost(self):
        self.field["terrain"]["bridges"] = [dict(start=self.start, end=dict(column=2, row=0), elevation=1)]
        self.field["costs"]["road"] = dict(baseCost=1, extraCost=0, extraChanceBasisPoints=0)
        data = dict(position=self.start, fp=5, fpUpdatedAt=0, fpLoginDate=None)
        charge(self.field, "field", data, dict(self.end, label="deck"), 0, "bridge")
        self.assertEqual(data["lastMovementCost"]["tileId"], "road")
        self.assertEqual(data["fp"], 4)

    def test_fp_recovery_and_roll(self):
        data = dict(position=self.start, fp=0, fpUpdatedAt=0, fpLoginDate=None)
        with self.assertRaises(RuleError):
            charge(self.field, "field", data, self.end, 179, "a")
        with patch("app.field_movement.secrets.randbelow", return_value=999):
            charge(self.field, "field", data, self.end, 360, "b")
        self.assertEqual(data["fp"], 0)
        self.assertEqual(data["lastMovementCost"]["cost"], 2)
        self.assertEqual(data["fpUpdatedAt"], 360)

    def test_charge_records_only_real_draws(self):
        data = dict(position=self.start, fp=5, fpUpdatedAt=0, fpLoginDate=None)
        cost = self.field["costs"]["dew"]
        with patch("app.field_movement.secrets.randbelow", return_value=9999) as sample:
            cost["extraChanceBasisPoints"] = 0
            charge(self.field, "field", data, self.end, 0, "free-extra")
            sample.assert_not_called()
            receipt = data["lastMovementCost"]
            self.assertIsNone(receipt["roll"])
            self.assertEqual((receipt["appliedExtraCost"], data["fp"]), (0, 4))

            cost["extraChanceBasisPoints"] = 10000
            charge(self.field, "field", data, self.end, 0, "always-extra")
            sample.assert_called_once_with(10000)
            receipt = data["lastMovementCost"]
            self.assertEqual((receipt["roll"], receipt["appliedExtraCost"], data["fp"]), (9999, 1, 2))


class FieldRoamingTests(TestCase):
    def setUp(self):
        self.field = dict(terrain=dict(columns=4, rows=1), edges=set(),
                          cells={(x, 0) for x in range(4)}, sizes=dict(a="small", b="small"),
                          spawn=dict(startPoint=dict(column=3, row=0), safeRadius=0))

    def monster(self, key, x, next_at=1):
        pos = dict(column=x, row=0)
        return dict(id=key, state="AVAILABLE", position=pos,
                    movement=dict(mode="ROAM", origin=pos.copy(), radius=1, interval=5, nextAt=next_at, turn=0))

    def test_initial_schedule_and_blocked_turn_advance_differently(self):
        from app.field_movement import roam

        monster = self.monster("a", 0, next_at=0)
        world = dict(monsters=[monster])
        self.field["spawn_cells"] = set()
        with patch("app.field_movement.random.uniform", return_value=1) as draw:
            self.assertTrue(roam(world, self.field, 1))
            self.assertEqual(monster["movement"]["turn"], 0)
            self.assertFalse(roam(world, self.field, 5))
            self.assertTrue(roam(world, self.field, 6))
            self.assertEqual(draw.call_count, 2)
        self.assertEqual(monster["movement"]["turn"], 1)
        self.assertEqual(monster["movement"]["nextAt"], 11)
        self.assertEqual(monster["position"], dict(column=0, row=0))

    def test_lower_id_claims_only_open_cell_before_later_monster(self):
        from app.field_movement import roam

        a, b = self.monster("a", 0), self.monster("b", 2)
        with patch("app.field_movement.random.uniform", return_value=1):
            self.assertTrue(roam(dict(monsters=[b, a]), self.field, 1))
        self.assertEqual(a["position"], dict(column=1, row=0))
        self.assertEqual(b["position"], dict(column=2, row=0))
        self.assertEqual(b["movement"]["turn"], 1)
