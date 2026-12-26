"""전투 표시와 AI 의사결정의 단위 및 반올림 계약."""

from unittest import TestCase

from app.domain.battle_stats import effective_healing, exact_hp, heal, healing_power, monster_attack


class BattleStatsTests(TestCase):
    def test_display_power_and_actual_healing(self):
        actor = dict(spiritHundredths=199)
        skill = dict(powerBasisPoints=5000)
        target = dict(hp=4, maxHp=4, hpOffset=17)
        power = healing_power(actor, skill)
        self.assertEqual(power, 99)
        self.assertEqual(effective_healing(actor, skill, target), 17)
        self.assertEqual(exact_hp(target), 383)
        heal(target, power)
        self.assertEqual(target, dict(hp=4, maxHp=4, hpOffset=0))

    def test_old_integer_hp_and_partial_loss(self):
        target = dict(hp=3, maxHp=4)
        self.assertEqual(exact_hp(target), 300)
        heal(target, -1)
        self.assertEqual(target, dict(hp=3, maxHp=4, hpOffset=1))

    def test_attack_rounds_only_after_both_rates(self):
        self.assertEqual(monster_attack(1, 1, 200), 25)
        self.assertEqual(monster_attack(1, 1, 0), 1)
