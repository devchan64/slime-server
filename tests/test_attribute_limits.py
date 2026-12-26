"""신체·영성의 소수 잔여분과 이전 장비 기록을 반영한 한도."""

from unittest import TestCase
from unittest.mock import patch

from app import postgres_game_tactics as tactics
from app.domain.vitality import maximum_health, starting_health
from app.postgres_game_inventory import bag


class AttributeLimitTests(TestCase):
    def capture(self, data, slots, **ap_rules):
        rules = dict(actionPoints=dict(weightGramsPerAp=500, **ap_rules), actions={}, legacyWeights={("old", 1): 500})
        unit = dict(equipment=dict(slots=slots))
        with patch.object(tactics, "catalog", return_value=rules):
            tactics.capture_tactics(unit, data)
        return unit

    def test_ledger_limits_apply_to_new_units_only(self):
        data = dict(attributes=dict(body=1))
        first = self.capture(data, {}, apPerAttributePoint=3, minimumEffectiveAp=2)
        heavy = self.capture(data, dict(main_hand=dict(weightG=8000)), apPerAttributePoint=3, minimumEffectiveAp=2)
        self.assertEqual((first["ap"], first["maxAp"]), (7, 7))
        self.assertEqual((heavy["ap"], heavy["maxAp"]), (2, 2))
        with self.assertRaises(ValueError):
            self.capture(data, {}, minimumEffectiveAp=False)

    def test_fractional_attributes_are_combined_before_ap_rounding(self):
        data = dict(attributes=dict(body=1, intellect=1, spirit=1), attributePrecisionPolicyVersion=2,
                    attributeFractionHundredths=dict(body=20, intellect=0, spirit=80))
        unit = self.capture(data, dict(main_hand=dict(weightG=499)))
        self.assertEqual((unit["ap"], unit["maxAp"], unit["spiritHundredths"]), (4, 4, 180))
        self.assertEqual(bag(data)["capacityG"], 21000)
        self.assertEqual(maximum_health(120), 11)
        self.assertEqual(starting_health(2), maximum_health(200))

    def test_shared_equipment_uses_legacy_weight_only_once(self):
        data = dict(attributes=dict(body=1), skills=dict(physical_activity=2))
        item = dict(instanceId="same", definitionId="old", definitionVersion=1)
        unit = self.capture(data, dict(main_hand=item, off_hand=item, head=None))
        self.assertEqual((unit["ap"], unit["maxAp"], unit["spiritHundredths"]), (4, 4, 100))
        self.assertEqual(bag(data)["capacityG"], 20000)
        self.assertIsNone(bag({})["capacityG"])

    def test_explicit_zero_weight_overrides_legacy_and_separate_slots_stack(self):
        data = dict(attributes=dict(body=1))
        item = dict(definitionId="old", definitionVersion=1, weightG=0)
        self.assertEqual(self.capture(data, dict(head=item))["ap"], 3)
        self.assertEqual(self.capture(data, dict(head=dict(weightG=750), feet=dict(weightG=750)))["ap"], 0)
