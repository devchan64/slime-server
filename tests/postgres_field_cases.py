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

    def test_fp_recovery_and_roll(self):
        data = dict(position=self.start, fp=0, fpUpdatedAt=0, fpLoginDate=None)
        with self.assertRaises(RuleError):
            charge(self.field, "field", data, self.end, 59, "a")
        with patch("app.postgres_game_field.secrets.randbelow", return_value=999):
            charge(self.field, "field", data, self.end, 120, "b")
        self.assertEqual(data["fp"], 0)
        self.assertEqual(data["lastMovementCost"]["cost"], 2)
        self.assertEqual(data["fpUpdatedAt"], 120)
