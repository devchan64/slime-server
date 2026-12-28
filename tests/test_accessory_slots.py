from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from app.application.inventory_queries import loadout_previews
from app.domain.equipment_slots import ACCESSORY_SLOTS, compatible_slots
from app.postgres_game_items import Loadout
from app.postgres_game_tactics import meets_skill_requirements


class AccessoryTests(TestCase):
    def test_slot_contract(self):
        self.assertEqual(ACCESSORY_SLOTS, ("accessory_1", "accessory_2", "accessory_3", "accessory_4"))
        for category in ("back", "feet", "tool", "accessory"):
            self.assertEqual(compatible_slots(category), ACCESSORY_SLOTS)
        for slot in ("main_hand", "body"):
            self.assertEqual(compatible_slots(slot), (slot,))
        for slot in ("off_hand", "tool", "feet", "back", "accessory_5"):
            with self.assertRaises(ValueError):
                Loadout(slot=slot, expectedVersion=1, requestId=uuid4(), instanceId=None, expectedInstanceVersion=None)

    def test_tool_must_be_working_and_in_an_accessory_slot(self):
        skill = dict(requiredToolId="capture-snare")
        tool = dict(category="tool", definitionId="capture-snare", currentDurability=1)
        for slot in ACCESSORY_SLOTS:
            actor = dict(equipment=dict(slots={slot:tool}))
            self.assertTrue(meets_skill_requirements(actor, "capture", skill))
            self.assertFalse(meets_skill_requirements(actor, "capture", dict(requiredToolId="folding-trap")))
            self.assertFalse(meets_skill_requirements(actor, "capture", dict(skill, requiredEquipment="longsword")))
        self.assertFalse(meets_skill_requirements(dict(equipment=dict(slots=dict(body=tool))), "capture", skill))
        tool["currentDurability"] = 0
        self.assertFalse(meets_skill_requirements(actor, "capture", skill))

    def test_preview_replaces_only_selected_accessory(self):
        slots = {slot:dict(instanceId=slot, weightG=n*500) for n,slot in enumerate(ACCESSORY_SLOTS[:3], 1)}
        item = dict(instanceId="new", slot="tool", equippedSlot=None, weightG=500)
        rules = dict(actionPoints=dict(weightGramsPerAp=500, minimumEffectiveAp=1))
        with patch("app.application.inventory_queries.catalog", return_value=rules):
            result = loadout_previews(dict(attributes=dict(body=10)), slots, [item])
        previews = result["accessoryActionPoints"]["new"]
        self.assertEqual([previews[k]["totalWeightG"] for k in ACCESSORY_SLOTS], [3000,2500,2000,3500])
        self.assertNotIn("new", result["equipActionPoints"])
        self.assertEqual(len(slots), 3)
