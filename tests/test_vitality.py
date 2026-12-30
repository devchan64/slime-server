"""HP·FP 원본 단위와 재시도 시각의 경계값."""

import unittest

from app.player_rest import rested, settle
from app.domain.field_points import grant_login_points, recover
from app.domain.player_precision import growth_cost
from app.domain.vitality import (
    maximum_health,
    reached_recovery_threshold,
    starting_health,
)


class VitalityTests(unittest.TestCase):
    def test_fractional_health_and_growth(self):
        self.assertEqual(starting_health(1), maximum_health(119))
        self.assertEqual(maximum_health(120), 11)
        record = dict(hp=5, healthPrecisionPolicyVersion=1, hpFractionHundredths=49)
        self.assertFalse(reached_recovery_threshold(record, 11))
        record.update(hpFractionHundredths=50)
        self.assertTrue(reached_recovery_threshold(record, 11))
        self.assertEqual([growth_cost(n) for n in (0, 19, 20)], [1, 100, 110])
        with self.assertRaises(ValueError):
            growth_cost(True)

    def test_preview_and_settlement_share_deadline(self):
        fields = dict(home=dict(spawn=dict(startPoint=dict(column=0, row=0), safeRadius=1)))
        for row, expected in [(1, 5), (2, 3)]:
            data = dict(
                mode="FIELD",
                hp=1,
                attributes=dict(body=1),
                fieldRestSettledAt=0,
                position=dict(column=0, row=row),
                lastMapId="home",
            )
            player = dict(data=data, seen=90)
            self.assertEqual(rested(data, player, 200, fields)["hp"], expected)
            self.assertEqual(data["hp"], 1)
            self.assertTrue(settle(player, fields, 200))
            self.assertFalse(settle(player, fields, 200))
            self.assertEqual(data["hp"], expected)

    def test_login_and_elapsed_time(self):
        data = dict(
            fp=598, fpFractionHundredths=80, fpPrecisionPolicyVersion=2, fpLoginDate=None, fpUpdatedAt=0
        )
        self.assertTrue(recover(data, 190))
        grant_login_points(data, "2026-01-01", 190)
        grant_login_points(data, "2026-01-01", 195)
        self.assertEqual((data["fp"], data["fpUpdatedAt"]), (999, 180))
        self.assertTrue(recover(data, 365))
        self.assertEqual((data["fp"], data["fpUpdatedAt"], data["fpFractionHundredths"]), (1000, 365, 0))
        self.assertFalse(recover(data, 364))
