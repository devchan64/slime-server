from unittest import TestCase

from app.domain.field_points import recovery_view


class FieldPointViewTest(TestCase):
    def test_minute_boundary_does_not_spend_or_write(self):
        data = dict(fp=0, fpUpdatedAt=100, fpLoginDate=None)
        self.assertEqual(recovery_view(data, 159.99)["fp"], 0)
        self.assertEqual(recovery_view(data, 160), dict(fp=1, fpMax=1000, fpNextChargeAt=220))
        self.assertEqual(recovery_view(data, 280)["fp"], 3)
        self.assertEqual(data, dict(fp=0, fpUpdatedAt=100, fpLoginDate=None))

    def test_full_balance_stops_timer(self):
        data = dict(fp=999, fpUpdatedAt=100, fpLoginDate=None)
        self.assertEqual(recovery_view(data, 160), dict(fp=1000, fpMax=1000, fpNextChargeAt=None))
