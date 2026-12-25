from unittest import TestCase

from app.postgres_game_economy import barter, permit_payment_options
from app.postgres_game_travel import Payment
from app.rule_errors import RuleError


class PermitPaymentTests(TestCase):
    def setUp(self):
        self.position = dict(column=31, row=16)
        self.field = dict(view=dict(guardCenters=[dict(id="gate", position=self.position)]),
                          policy=dict(issuancePriceP=5))
        self.player = dict(position=self.position, coins=0, materials={"moth-dust": 2})

    def test_insufficient_and_exact_payment(self):
        options = permit_payment_options(self.field, self.player)
        self.assertEqual(options["priceP"], 5)
        self.assertEqual(options["materials"][0]["unitValueP"], 2)
        payment = Payment(cashP=0, materials={"moth-dust": 2})
        with self.assertRaises(RuleError) as error:
            barter(self.player, payment, 5)
        self.assertEqual(error.exception.code, "INSUFFICIENT_PERMIT_VALUE")
        self.assertEqual(self.player["materials"], {"moth-dust": 2})
        self.player["coins"] = 1
        payment.cashP = 1
        self.assertEqual(barter(self.player, payment, 5), payment.model_dump())

    def test_refined_and_unknown_stock(self):
        self.player.update(refinedMaterials={"moth-pigment-low": 1}, materials={"unknown": 4})
        options = permit_payment_options(self.field, self.player)
        self.assertEqual([item["unitValueP"] for item in options["materials"]], [5])
        barter(self.player, Payment(cashP=0, materials={"moth-pigment-low": 1}), 5)
        for key in ("unknown", "moth-pigment-low"):
            with self.assertRaises(RuleError) as error:
                barter(self.player, Payment(cashP=0, materials={key: 2}), 5)
            self.assertEqual(error.exception.code, "INSUFFICIENT_ITEMS")

    def test_away_from_guard(self):
        self.player["position"] = dict(column=30, row=16)
        self.assertIsNone(permit_payment_options(self.field, self.player))
