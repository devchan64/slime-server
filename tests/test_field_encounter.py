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
        monster = dict(id="m", state="AVAILABLE", position=cell(4), monsterInstanceId=str(uuid4()))
        data = dict(position=cell(0), skills=dict(scouting=1, literacy=2), fp=2)
        field = dict(name="sample", slots=dict(m=dict(encounter=dict(enemyCount=5))))
        args = (None, dict(data=data), dict(monsters=[monster]), {}, field, "m", 10)
        before = deepcopy(data)
        with (
            patch.object(observation, "rules", return_value=(None, policy, dict(version=2), None)),
            patch.object(observation, "randbelow", return_value=15) as draw,
            patch.object(observation, "grade", return_value="EVEN"),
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
            self.assertNotIn("scoutingRepeatHistory", data)
            self.assertEqual(data["fp"], 0)
            self.assertEqual(draw.call_count, 2)
