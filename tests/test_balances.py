"""결제·보상과 소진된 재료의 저장 규칙."""

import unittest

from app.rule_errors import RuleError
from app.stock import debit
from app.domain.rewards import apply_currency_reward, pay_cost


class BalanceTests(unittest.TestCase):
    def test_zero_cost_and_exact_balance(self):
        self.assertEqual(pay_cost(3, 0), 3)
        self.assertEqual(pay_cost(3, 3), 0)
        self.assertEqual(apply_currency_reward(0, 3), 3)
        for invalid in (-1, True, 1.5):
            with self.assertRaises(ValueError):
                pay_cost(3, invalid)
            with self.assertRaises(ValueError):
                apply_currency_reward(3, invalid)
        with self.assertRaises(ValueError):
            pay_cost(1, 2)

    def test_failed_debit_keeps_stock(self):
        data = dict(material=dict(ore=2))
        for invalid in (0, 3, True, 0.5):
            with self.assertRaises(RuleError) as failure:
                debit(data, "material", "ore", invalid)
            self.assertEqual(failure.exception.code, "INSUFFICIENT_ITEMS")
            self.assertEqual(data["material"], {"ore": 2})
        debit(data, "material", "ore", 2)
        self.assertEqual(data["material"], {})
