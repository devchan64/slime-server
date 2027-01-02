"""목표 레벨의 조건과 SP 결제는 같은 명령에서 한 번만 확정한다."""
from copy import deepcopy
from unittest import TestCase

from app import rule_codes
from app.domain.skill_growth import REQUIREMENTS, level_requirements, validate_growth_rules
from app.domain.skill_loadout import SKILL_INDEX
from app.postgres_game_inventory import catalog
from app.postgres_game_progression import grow_skill, next_skill_shortfalls
from app.rule_errors import RuleError


class GrowthRequirementsTests(TestCase):
    def setUp(self):
        self.index = catalog()[SKILL_INDEX]
        self.data = dict(name="sample", mode="LOBBY", sp=100, cp=0, cpGeneral=0, cpSeasonal=0,
                         attributes=dict(body=4, intellect=1, spirit=1),
                         skills=dict(physical_activity=3, longsword_technique=6))

    def test_commerce_only_requires_intellect_and_speaking(self):
        validate_growth_rules(self.index)
        self.assertTrue({"mathematics", "science"}.isdisjoint(self.index[REQUIREMENTS]))
        for level in (1, 4, 7, 10):
            self.assertEqual(level_requirements(self.index, "commerce", level),
                             {"intellect": (level + 1) // 2, "speaking": (level + 2) // 3})

    def test_unmet_prerequisite_does_not_spend_or_equip(self):
        before = deepcopy(self.data)
        self.assertEqual(next_skill_shortfalls(self.data, "longsword_technique"),
                         {"physical_activity": dict(current=3, required=4)})
        with self.assertRaises(RuleError) as failure:
            grow_skill(self.data, "longsword_technique")
        self.assertEqual(failure.exception.code, rule_codes.SKILL_GROWTH_REQUIRED)
        self.assertEqual(self.data, before)
        self.data["skills"]["physical_activity"] = 4
        grow_skill(self.data, "longsword_technique")
        self.assertEqual(self.data["skills"]["longsword_technique"], 7)
        self.assertLess(self.data["sp"], 100)

    def test_fraction_does_not_round_up_or_use_equipment(self):
        self.data.update(attributePrecisionPolicyVersion=2,
                         attributeFractionHundredths=dict(body=0, intellect=99, spirit=99),
                         skills=dict(fire_magic=0), skillGrowthBaselines=dict(fire_magic=0))
        before = deepcopy(self.data)
        with self.assertRaises(RuleError):
            grow_skill(self.data, "fire_magic")
        self.assertEqual(self.data, before)
        self.data["attributes"].update(intellect=2, spirit=2)
        grow_skill(self.data, "fire_magic")
        self.assertEqual(self.data["skills"]["fire_magic"], 1)

    def test_advanced_requirement_and_no_level_cap(self):
        self.assertEqual(level_requirements(self.index, "escort_tactics", 3), dict(body=2, intellect=1))
        self.assertEqual(level_requirements(self.index, "escort_tactics", 4),
                         dict(body=2, intellect=2, defense_technique=1))
        self.assertEqual(level_requirements(self.index, "ice_magic", 10), dict(intellect=5, spirit=9))
        self.data.update(skills=dict(escort_tactics=3))
        for levels in ({}, dict(defense_technique=0)):
            self.data["skills"].update(levels)
            self.assertIn("defense_technique", next_skill_shortfalls(self.data, "escort_tactics"))

    def test_catalog_rejects_missing_rule_bad_curve_unknown_reference_and_cycle(self):
        for replacement in (None, dict(body="bad"), dict(unknown="half"), dict(hunting="third")):
            index = deepcopy(self.index)
            index[REQUIREMENTS]["physical_activity"] = replacement
            with self.assertRaises(ValueError):
                validate_growth_rules(index)
