"""회복 전 실제 HP 판정과 정수·소수 저장 형식의 호환성."""

from copy import deepcopy
from unittest import TestCase

from app import rule_codes
from app.domain.health_precision import display_health_ceiling, write_health_hundredths
from app.domain.vitality import player_health
from app.postgres_game_inventory import heal
from app.postgres_game_recovery import first_aid
from app.rule_errors import RuleError


class HealingLimitTests(TestCase):
    def setUp(self):
        self.data = dict(mode="FIELD", attributes=dict(body=1), hp=9, skills=dict(first_aid=1, literacy=2),
                         consumables={"clean-bandage": 1}, healthRecoveryPending=True, soloRecoveryAt=10)

    def test_displayed_maximum_still_allows_last_hundredth(self):
        write_health_hundredths(self.data, 999, 10)
        self.assertEqual(display_health_ceiling(self.data), 10)
        self.assertFalse(player_health(self.data).full)
        first_aid(self.data, None)
        self.assertTrue(player_health(self.data).full)
        self.assertEqual(self.data["hpFractionHundredths"], 0)
        self.assertEqual(self.data["consumables"], {})
        self.assertNotIn("soloRecoveryAt", self.data)

    def test_full_rejection_precedes_bandage_lookup_and_preserves_state(self):
        self.data["hp"] = 10
        before = deepcopy(self.data)
        for action, arg in [(heal, 1), (first_aid, None), (first_aid, "missing")]:
            with self.assertRaises(RuleError) as error:
                action(self.data, arg)
            self.assertEqual(error.exception.code, rule_codes.HEALTH_ALREADY_FULL)
            self.assertEqual(self.data, before)

    def test_integer_record_stays_legacy_and_clears_pending_at_half(self):
        self.data["hp"] = 0
        self.assertTrue(player_health(self.data).depleted)
        heal(self.data, 4)
        self.assertTrue(self.data["healthRecoveryPending"])
        heal(self.data, 1)
        self.assertFalse(self.data["healthRecoveryPending"])
        self.assertNotIn("soloRecoveryAt", self.data)
        self.assertNotIn("hpFractionHundredths", self.data)
        self.assertNotIn("healthPrecisionPolicyVersion", self.data)

    def test_invalid_record_rejected_before_write(self):
        self.data["hpFractionHundredths"] = 50
        before = deepcopy(self.data)
        with self.assertRaises(ValueError):
            write_health_hundredths(self.data, 500, 10)
        self.assertEqual(self.data, before)
