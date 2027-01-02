from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase

from app import story_first_hunt as hunt
from app.application.world_entry import initial
from app.postgres_game_observation import combat_points


class GaramStartTests(TestCase):
    def setUp(self):
        self.data = deepcopy(initial())
        self.data.update(hp=2, achievements={}, seasonalAchievements={}, achievementSeasonId="initial",
                         skillGrowthBaselines=self.data["skills"].copy(), garamPlayback={})
        hunt.begin(self.data, hunt.SCENE, hunt.WALK)

    def advance(self, stop):
        body = SimpleNamespace(stepRequestId="step", action=hunt.COMMAND + stop, requestId="request")
        return hunt.confirm(self.data, dict(requestId="step"), body, "sample")

    def test_free_lessons_after_deferring_hunts(self):
        self.assertEqual(self.data["skills"], {"physical_activity": 1, "literacy": 1})
        self.assertEqual(self.data["attributes"], dict(body=1, intellect=1, spirit=1))
        self.assertEqual(self.data["battleSkillLoadout"], [])
        self.assertEqual(combat_points(self.data), 0)
        self.assertFalse(self.advance(hunt.Stop.START))
        self.assertNotIn(hunt.CUT, self.data["skills"])
        self.assertTrue(self.advance(hunt.Stop.CRAWLER))
        self.assertEqual(self.data["hp"], 10)
        self.assertEqual(self.data["battleSkillLoadout"], ["longsword_technique"])
        self.assertEqual(self.data["skillGrowthBaselines"][hunt.CUT], 1)
        self.advance(hunt.Stop.SLIME)
        self.advance(hunt.Stop.ROAD)
        self.assertNotIn(hunt.SPEAKING, self.data["skills"])
        self.advance(hunt.Stop.DELIVERY)
        self.assertEqual(self.data["skills"]["speaking"], 1)
        self.assertEqual((self.data["cp"], self.data["sp"]), (0, 0))

    def test_completed_hunts_skip_both_stops_but_keep_lesson(self):
        for species in hunt.HUNTS.values():
            self.data["achievements"]["general-hunt-" + species] = dict(completedAt=1)
        self.assertTrue(self.advance(hunt.Stop.START))
        self.assertEqual(self.data["garamPlayback"]["firstEscort"]["stop"], "road")

    def test_existing_character_keeps_training_and_loadout(self):
        self.data["skills"].update(longsword_technique=3, speaking=2)
        self.data["skillGrowthBaselines"].update(longsword_technique=0)
        self.advance(hunt.Stop.START)
        self.assertFalse(self.advance(hunt.Stop.CRAWLER))
        self.assertEqual(self.data["hp"], 2)
        self.assertEqual(self.data["skills"][hunt.CUT], 3)
        self.assertEqual(self.data["skillGrowthBaselines"][hunt.CUT], 0)
        self.assertEqual(self.data["battleSkillLoadout"], [])

    def test_first_hunt_applies_only_to_current_unfinished_target(self):
        monster = dict(enemyCount=2)
        encounter = dict(speciesId="slime", enemyCount=2)
        self.advance(hunt.Stop.START)
        self.assertTrue(hunt.practice_target(self.data, "meadow", "reed-crawler"))
        self.assertFalse(hunt.practice_target(self.data, "other", "reed-crawler"))
        self.assertEqual(hunt.encounter_count(self.data, "meadow", monster, encounter), 2)
        self.advance(hunt.Stop.CRAWLER)
        self.assertFalse(hunt.practice_target(self.data, "meadow", "reed-crawler"))
        self.assertEqual(hunt.encounter_count(self.data, "meadow", monster, encounter), 1)
        self.assertEqual(monster["enemyCount"], 2)
        self.data["achievements"]["general-hunt-slime"] = dict(completedAt=1)
        self.assertEqual(hunt.encounter_count(self.data, "meadow", monster, encounter), 2)

    def test_lesson_restores_grown_maximum_and_clears_recovery(self):
        self.data["attributes"]["body"] = 2
        self.data.update(healthRecoveryPending=True, soloRecoveryAt=123,
                         healthPrecisionPolicyVersion=1, hpFractionHundredths=50)
        self.advance(hunt.Stop.START)
        self.advance(hunt.Stop.CRAWLER)
        self.assertEqual((self.data["hp"], self.data["hpFractionHundredths"]), (15, 0))
        self.assertFalse(self.data["healthRecoveryPending"])
        self.assertNotIn("soloRecoveryAt", self.data)

    def test_garam_starts_with_armor_and_keeps_training_sword(self):
        from unittest.mock import MagicMock, patch
        from app.application import world_entry as entry
        profile = entry.initial()
        self.assertNotIn("training-armor", entry.catalog()["craft"])
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = {"id": "player"}
        fields = {profile["startMapId"]: {"cells": {entry.point(profile["startPosition"])}}}
        with patch.object(entry, "refresh"), patch.object(entry, "history") as history:
            entry.create(db, "player", SimpleNamespace(nickname="가람", expectedVersion=0),
                         fields, 1700000000, account_primary=False)
        items = [params for (sql, params), _ in db.execute.call_args_list
                 if "INSERT INTO game.equipment_instances" in sql]
        self.assertEqual(len(items), 2)
        sword, armor = sorted(items, key=lambda row: row[2], reverse=True)
        self.assertEqual((sword[2], sword[-1]), ("training-longsword", None))
        self.assertEqual((armor[2], armor[-1]), ("training-armor", "body"))
        self.assertEqual(armor[4].obj["name"], "훈련용 갑옷")
        self.assertEqual(armor[4].obj["statBonus"], {"attackFlat": 0, "defenseFlat": 1})
        self.assertEqual(armor[5:7], (30, 30))
        self.assertEqual(history.call_count, 2)
