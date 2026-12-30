from unittest import TestCase

from app.domain.field_points import recovery_view


class FieldPointViewTest(TestCase):
    def test_three_minute_boundary_does_not_spend_or_write(self):
        data = dict(fp=0, fpUpdatedAt=100, fpLoginDate=None)
        self.assertEqual(recovery_view(data, 279.99)["fp"], 0)
        self.assertEqual(recovery_view(data, 280), dict(fp=1, fpMax=1000, fpNextChargeAt=460))
        self.assertEqual(recovery_view(data, 640)["fp"], 3)
        self.assertEqual(data, dict(fp=0, fpUpdatedAt=100, fpLoginDate=None))

    def test_full_balance_stops_timer(self):
        data = dict(fp=999, fpUpdatedAt=100, fpLoginDate=None)
        self.assertEqual(recovery_view(data, 280), dict(fp=1000, fpMax=1000, fpNextChargeAt=None))

    def test_shared_login_and_partial_interval_across_seoul_midnight(self):
        from datetime import datetime
        from app.application.world_entry import SEOUL, daily_points
        from app.domain.field_points import recover

        start = datetime(2026, 1, 1, 23, 59, 30, tzinfo=SEOUL).timestamp()
        data = {}
        daily_points(data, start)
        daily_points(data, start + 29)
        self.assertEqual(data["fp"], 400)
        daily_points(data, start + 30)
        daily_points(data, start + 179)
        self.assertEqual(data["fp"], 800)
        recover(data, start + 180)
        self.assertEqual((data["fp"], data["fpUpdatedAt"]), (801, start + 180))
        recover(data, start + 719)
        self.assertEqual((data["fp"], data["fpUpdatedAt"]), (803, start + 540))

    def test_full_time_cannot_be_saved_and_negative_fraction_survives(self):
        from app.domain.field_points import recover

        data = dict(fp=-1, fpUpdatedAt=0, fpLoginDate=None, fpFractionHundredths=75,
                    fpPrecisionPolicyVersion=2)
        recover(data, 180)
        self.assertEqual((data["fp"], data["fpFractionHundredths"]), (0, 75))
        recover(data, 864000)
        self.assertEqual((data["fp"], data["fpFractionHundredths"]), (1000, 0))
        recover(data, 864179)
        data["fp"] -= 1
        self.assertEqual(recovery_view(data, 864180)["fp"], 999)
        self.assertEqual(recovery_view(data, 864359)["fp"], 1000)
