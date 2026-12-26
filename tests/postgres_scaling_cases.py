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
