from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from app import postgres_game_observation as observation, rule_codes
from app.domain.field_encounter import aggressive_monster, can_engage, in_engage_range
from app.rule_errors import RuleError


def cell(x):
    return dict(column=x, row=0)


class FieldEncounterTests(TestCase):
    def test_only_live_aggressors_compete_with_default_radius(self):
        player = dict(position=cell(0))
        template = dict(position=cell(2), state="AVAILABLE", disposition="AGGRESSIVE", monsterInstanceId="live")
        monsters = [dict(template, id="b"), dict(template, id="a"),
                    dict(template, id="c", position=cell(0), state="RESERVED"),
                    dict(template, id="d", position=cell(1), monsterInstanceId=None)]
        slots = {m["id"]: dict(group={}) for m in monsters}
        self.assertIs(aggressive_monster(player, slots, dict(monsters=monsters)), monsters[1])
        for monster in monsters[2:]:
            self.assertFalse(can_engage(monster, dict(slots=slots)))
        self.assertFalse(in_engage_range(player, monsters[0]))
        player.update(position=cell(1))
        self.assertTrue(in_engage_range(player, monsters[0]))
        player.update(position=cell(2))
        self.assertTrue(in_engage_range(player, monsters[0]))

    def test_scout_checks_range_before_draw_and_charges_each_valid_attempt(self):
        policy = dict(minimumUseLevel=1, literacyRequired=2, fpCost=1, validSeconds=60,
                      ranges=[dict(minimumLevel=1, tiles=3)], countBandMinimums=[1, 2, 4, 7],
                      success=dict(basePercent=40, levelBonusPercent=20, distancePenaltyPercent=15,
                                   repeatBonusPercent=10, repeatDistancePenaltyPercent=2, maximumPercent=95))
        monster = dict(id="m", state="AVAILABLE", enemyCount=5, position=cell(4), monsterInstanceId=str(uuid4()))
        data = dict(position=cell(0), skills=dict(scouting=1, literacy=2), fp=2)
        field = dict(name="sample", slots=dict(m=dict(encounter=dict(speciesId="boar", enemyCount=1))))
        args = (None, dict(data=data), dict(monsters=[monster]), {}, field, "m", 10)
        before = deepcopy(data)
        with (
            patch.object(observation, "rules", return_value=(None, policy, dict(version=2), None)),
            patch.object(observation, "randbelow", return_value=15) as draw,
            patch.object(observation, "grade", return_value="EVEN") as grade,
        ):
            with self.assertRaises(RuleError) as error:
                observation.scout(*args)
            self.assertEqual(error.exception.code, rule_codes.SCOUTING_OUT_OF_RANGE)
            self.assertEqual(data, before)
            draw.assert_not_called()
            monster.update(position=cell(3))
            # 첫 성공률 15%에서 실패한 같은 추첨값이 재시도 보너스 4%로 성공한다.
            self.assertFalse(observation.scout(*args)["succeeded"])
            self.assertEqual(data["fp"], 1)
            self.assertEqual(data["scoutingRepeatHistory"]["m"]["failedAttempts"], 1)
            result = observation.scout(*args)
            self.assertEqual(result["countBand"], dict(minimumCount=4, maximumCount=6))
            self.assertEqual(grade.call_args.args[1]["enemyCount"], 5)
            self.assertEqual(field["slots"]["m"]["encounter"]["enemyCount"], 1)
            self.assertNotIn("scoutingRepeatHistory", data)
            self.assertEqual(data["fp"], 0)
            self.assertEqual(draw.call_count, 2)


class ObservationPolicyTests(TestCase):
    def test_exploration_charges_only_accepted_attempts_and_reopens_at_expiry(self):
        field = dict(name="map", cells={(4, 0)}, spawn=dict(startPoint=cell(0), safeRadius=1))
        for kind in ("mineral", "treasure"):
            skills = dict(literacy=2, mineral_exploration=1, treasure_exploration=1)
            data = dict(fp=4, position=cell(2), skills=skills, coins=1)
            with self.subTest(kind=kind), patch.object(observation, "randbelow", side_effect=[50, 49]):
                failed = observation.explore(data, field, cell(4), kind, 100)
                self.assertIsNone(failed["reward"])
                self.assertEqual((data["fp"], failed["nextAttemptAt"]), (2, 130))
                before = deepcopy(data)
                with self.assertRaises(RuleError) as error:
                    observation.explore(data, field, cell(4), kind, 129)
                self.assertEqual(error.exception.code, rule_codes.EXPLORATION_COOLDOWN)
                self.assertEqual(data, before)
                success = observation.explore(data, field, cell(4), kind, 130)
                self.assertEqual((data["fp"], success["nextAttemptAt"]), (0, 86530))
                if kind == "mineral":
                    self.assertEqual(data["materials"], {"iron-ore": 1})
                else:
                    self.assertEqual(data["coins"], 6)

    def test_risk_boundaries_exclude_recovering_members(self):
        team = [dict(hp=1), dict(hp=0), dict(hp=1, healthRecoveryPending=True)]
        with patch.object(observation, "combat_points", return_value=4), patch.object(
            observation, "enemy_points", return_value=1
        ):
            for count, grade in [(2, "LOW"), (3, "EVEN"), (5, "HIGH"), (8, "VERY_HIGH")]:
                self.assertEqual(observation.grade(team, dict(enemyCount=count)), grade)
            self.assertEqual(observation.grade([], dict(enemyCount=0)), "UNKNOWN")
