"""엔진 이관 전 서버의 소수 처리와 배율 적용 순서를 고정한다."""

from unittest import TestCase
from unittest.mock import patch

from app import hunt_drops, postgres_game_economy as economy
from app.combat_stats import player_stats
from app.postgres_game_tactics import GUILD_THRUST, equip_guild_novice, skill_damage


class ScalingTests(TestCase):
    def test_magic_keeps_fraction_until_power_and_defense_are_scaled(self):
        actor = dict(spiritHundredths=199)
        action = dict(effect="magic_damage", powerBasisPoints=15000, defenseBasisPoints=5000)
        target = dict(defense=3)
        # 13.98 × 1.5는 20, 방어 3 × 2 × 0.5는 3이다.
        self.assertEqual(skill_damage(actor, action, target, 2), 17)
        self.assertEqual(skill_damage(actor, action, dict(target, guard=True), 2), 8)
        self.assertEqual(skill_damage(actor, action, dict(defense=99, guard=True), 2), 1)

    def test_spear_uses_intended_distance_and_recipient_defense(self):
        actor = dict(id="loan:1", owner="loan:1", sourceKind="GUILD", side="ally",
                     attack=19, position=dict(column=0, row=0))
        equip_guild_novice(actor)
        action = actor["battleSkillActions"][GUILD_THRUST]
        target = dict(defense=2, position=dict(column=2, row=0))
        intended = dict(position=dict(column=1, row=0))
        self.assertEqual(skill_damage(actor, action, target, 1, intended=intended), 7)
        self.assertEqual(skill_damage(actor, action, target, 1), 17)

    def test_player_attack_applies_support_before_floor(self):
        player = dict(attributes=dict(body=1, intellect=1, spirit=1), attributePrecisionPolicyVersion=2,
                      attributeFractionHundredths=dict(body=49, intellect=0, spirit=0),
                      skills=dict(physical_activity=1))
        self.assertEqual(player_stats(player), (13, 1))

    def test_drop_rate_floors_and_caps_level_without_mutating_source(self):
        policy = dict(difficultyBySpecies={"sample": 1}, efficiencyBasisPointsByDifficulty={"1": [0, 5000]})
        drop = dict(materials=[dict(chanceBasisPoints=3)])
        with patch.object(hunt_drops, "release", return_value=(None, None, None, None, policy)):
            self.assertEqual(hunt_drops.adjusted(drop, "sample", 9)["materials"][0]["chanceBasisPoints"], 1)
        self.assertEqual(drop["materials"][0]["chanceBasisPoints"], 3)

    def test_citizenship_rounds_half_up(self):
        policy = dict(issuanceBasePriceP=1, version=1, quoteSeconds=30)
        with patch.object(economy, "citizenship_policy", return_value=policy), patch.object(
            economy, "city_rate", side_effect=[14999, 15000]
        ):
            self.assertEqual(economy.quote(None, "sample", 0)["priceP"], 1)
            self.assertEqual(economy.quote(None, "sample", 0)["priceP"], 2)

    def test_bookshop_rounds_without_losing_large_integer_precision(self):
        player = dict(id=1, data=dict(citizenships=[
            dict(playerId=1, cityId="sample", source="initial", startsAt=0, expiresAt=2)
        ]))
        with patch.object(economy, "facilities", return_value={"shop": dict(cityId="sample")}), \
             patch.object(economy, "city_rate", return_value=15000), \
             patch.object(economy, "cards", return_value={"book": dict(basePriceP=2**60 + 1)}), \
             patch.object(economy, "card_info", return_value={}):
            books = economy.bookshop(None, player, "shop", 1)
        self.assertEqual(books[0]["priceP"], 3 * 2**59 + 2)


class BattleDrawTests(TestCase):
    def test_player_and_support_weapon_draw_once_before_wear(self):
        from app.postgres_game_combat import wear_support_weapon
        from app.postgres_game_inventory import wear_weapon

        for chance, roll, worn in [(0, 0, False), (1000, 1000, False), (1000, 999, True), (10000, 9999, True)]:
            battle = dict(equipmentWearPolicy=dict(chanceBasisPoints=chance, loss=1))
            weapon = dict(currentDurability=2)
            equipment = dict(slots=dict(main_hand=weapon))
            player = dict(id="player", data=dict(equipmentLoadout=equipment))
            with self.subTest(chance=chance, roll=roll), patch("secrets.randbelow", return_value=roll) as draw:
                with patch("app.postgres_game_inventory.locked_weapon", side_effect=LookupError) as lock:
                    if worn:
                        with self.assertRaises(LookupError):
                            wear_weapon(None, player, battle, 0)
                    else:
                        wear_weapon(None, player, battle, 0)
                    self.assertEqual(lock.call_count, int(worn))
                draw.assert_called_once_with(10000)
                self.assertEqual(weapon["currentDurability"], 2)
                draw.reset_mock()
                wear_support_weapon(battle, dict(equipment=equipment))
                draw.assert_called_once_with(10000)
                self.assertEqual(weapon["currentDurability"], 1 if worn else 2)

    def test_surrender_draw_sequence_and_saved_rolls(self):
        from unittest.mock import call
        from app.postgres_game_combat import loot

        drops = dict(coins=4, materials=[
            dict(materialId="a", chanceBasisPoints=0),
            dict(materialId="b", chanceBasisPoints=10000, minimum=1, maximum=3),
        ])
        battle = dict(id="b", units=[dict(id="e", side="enemy", hp=0)], drops=drops)
        with patch("secrets.randbelow", side_effect=[0, 9999, 1, 4999, 5000]) as draw:
            result = loot(battle, "SURRENDER")
        self.assertEqual(draw.call_args_list, [call(10000), call(10000), call(3), call(10000), call(10000)])
        self.assertEqual(battle["lootRolls"], [
            dict(unitId="e", materialId="a", roll=0, quantity=0),
            dict(unitId="e", materialId="b", roll=9999, quantity=1),
        ])
        self.assertEqual(result["materials"], [dict(materialId="b", quantity=1)])

    def test_draw_failure_preserves_previous_loot_history(self):
        from app.postgres_game_combat import loot

        item = dict(materialId="a", chanceBasisPoints=10000, minimum=1, maximum=2)
        battle = dict(id="b", units=[dict(id="e", side="enemy", hp=0)],
                      drops=dict(coins=0, materials=[item]), lootRolls=["previous"])
        with patch("secrets.randbelow", side_effect=[1, RuntimeError]), self.assertRaises(RuntimeError):
            loot(battle, "WIN")
        self.assertEqual(battle["lootRolls"], ["previous"])


class RateBoundaryTests(TestCase):
    def test_loan_tolerance_preserves_fractional_boundaries(self):
        from app import loan_formation

        with patch.object(loan_formation, "catalog", return_value=(dict(toleranceBasisPoints=1000),)):
            self.assertTrue(loan_formation.eligible(10, 9))
            self.assertTrue(loan_formation.eligible(10, 11))
            self.assertFalse(loan_formation.eligible(11, 9))
            self.assertFalse(loan_formation.eligible(11, 13))
            self.assertFalse(loan_formation.eligible(1, True))

    def test_city_rates_keep_empty_default_limits_and_half_up_rounding(self):
        self.assertEqual(economy.rates(dict(a=0, b=0)), dict(a=20000, b=20000))
        self.assertEqual(economy.rates(dict(a=0, b=1)), dict(a=10000, b=30000))
        self.assertEqual(economy.rates(dict(a=33, b=95)), dict(a=10313, b=29688))


class BattleHealthTests(TestCase):
    def test_saved_fraction_and_battle_offset_use_opposite_directions(self):
        from app.domain.battle_stats import exact_hp, heal
        from app.domain.health_precision import display_health_ceiling, read_health_hundredths

        saved = dict(hp=1, hpFractionHundredths=40, healthPrecisionPolicyVersion=1)
        unit = dict(hp=display_health_ceiling(saved), hpOffset=60, maxHp=2)
        self.assertEqual(exact_hp(unit), read_health_hundredths(saved))
        heal(unit, -100)
        self.assertEqual((unit["hp"], unit["hpOffset"]), (1, 60))
        self.assertEqual(read_health_hundredths(saved), 140)

    def test_healing_preview_and_actual_gain_agree_at_cap(self):
        from app.domain.battle_stats import effective_healing, exact_hp, heal, healing_power

        actor = dict(spiritHundredths=135)
        action = dict(powerBasisPoints=15000)
        target = dict(hp=5, maxHp=5, hpOffset=1)
        before = exact_hp(target)
        gain = effective_healing(actor, action, target)
        self.assertEqual(gain, 1)
        heal(target, healing_power(actor, action))
        self.assertEqual(exact_hp(target) - before, gain)
        self.assertEqual(target["hpOffset"], 0)
