from unittest import TestCase

from app.domain import raw_stock, world_drops as drops


class WorldDrops(TestCase):
    def setUp(self):
        self.policy = dict(skillId="monster_dissection", version=2)
        self.data = dict(openWorldOnly=True, skills=dict(monster_dissection=4))
        self.battle = dict(id="battle", monsterInstanceId="spawn", participants=["hero"],
                           units=[dict(id=key, side="enemy", appearance="wolf", hp=0) for key in ("x","y")],
                           worldBattleActors=["hero"], lootRolls=[])
        drops.freeze(self.battle, self.policy, [("hero", "hero", self.data)])

    def test_operator_uses_source_id_then_unit_id(self):
        party = [("a","z",self.data), ("c","b",self.data), ("b","b",self.data),
                 ("d","a",dict(skills=dict(monster_dissection=6),skillUseLocks=dict(monster_dissection=True)))]
        drops.freeze(self.battle, self.policy, party)
        self.policy["version"] = 3
        snap = self.battle["dissectionSnapshot"]
        self.assertEqual((snap["operatorId"],snap["level"],snap["policy"]["version"]), ("b",4,2))

    def test_mixed_finishes_and_split_keep_individual_origins(self):
        for i, unit in enumerate(self.battle["units"]):
            action = ("ATTACK","SKILL")[i]
            drops.record_finish(self.battle, dict(id="hero"), unit, i, action, 3, None)
            self.battle["lootRolls"].append(dict(unitId=unit["id"], materialId="hide", quantity=2,
                speciesId="wolf", preservation=drops.condition(self.battle,unit)))
        drops.grant(self.data, self.battle, "hero", [dict(materialId="hide",quantity=4)], 42)
        rows = self.data["rawMaterialBatches"]["hide"]
        self.assertEqual([(r["unitId"],r["preservation"]) for r in rows],[("x","intact"),("y","normal")])
        raw_stock.set_protection(self.data,"hide",rows[0]["batchId"],1,1,True)
        self.assertEqual([r["itemSequences"] for r in rows],[[1],[3,4],[2]])
        raw_stock.consume(self.data,"hide",3)
        self.assertEqual(rows[0]["itemSequences"],[2])
        self.assertEqual(self.data["worldResearchEvidence"]["wolf"]["undamaged"]["unitId"],"x")

    def test_support_and_inactive_player_do_not_get_samples(self):
        self.battle.update(worldBattleActors=[],worldDropRecipients=dict(hide=["support","hero"]),
            lootRolls=[dict(unitId="x",speciesId="wolf",materialId="hide",quantity=2,preservation="intact")])
        drops.grant(self.data,self.battle,"hero",[dict(materialId="hide",quantity=1)],42)
        self.assertNotIn("worldResearchEvidence",self.data)
        only, = self.data["rawMaterialBatches"]["hide"]
        self.assertEqual(only["itemSequences"],[2])
        self.assertFalse(only["direct"])

    def test_missing_new_finish_is_not_silently_downgraded(self):
        unit = self.battle["units"][0]
        with self.assertRaises(ValueError):
            drops.condition(self.battle,unit)
        self.assertEqual(drops.condition({},unit),"unrecorded")

    def test_support_keeps_quality_and_rejects_duplicate_sequences_before_credit(self):
        self.battle.update(
            worldDropRecipients=dict(hide=["hero", "support", "support"]),
            lootRolls=[
                dict(unitId="x", speciesId="wolf", materialId="hide", quantity=2, preservation="intact"),
                dict(unitId="y", speciesId="wolf", materialId="hide", quantity=1, preservation="normal"),
            ],
        )
        origins = drops.support_origins(self.battle, "support")
        materials = [dict(materialId="hide", quantity=2)]
        with self.assertRaises(ValueError):
            drops.receive_support(self.data, "reward", materials, origins[:1] * 2)
        self.assertNotIn("rawMaterialBatches", self.data)
        drops.receive_support(self.data, "reward", materials, origins)
        rows = self.data["rawMaterialBatches"]["hide"]
        self.assertEqual([(r["preservation"], r["itemSequences"]) for r in rows],
                         [("intact", [2]), ("normal", [3])])
        self.assertNotIn("worldResearchEvidence", self.data)

    def test_surrender_preserves_rotation_and_maps_survivors_to_support_dice(self):
        from unittest.mock import patch
        from app.postgres_game_combat import loot

        self.battle.update(participants=["z", "a"], drops=dict(coins=1, materials=[
            dict(materialId="hide", chanceBasisPoints=10000, minimum=2, maximum=2)
        ]))
        self.battle["dissectionSnapshot"]["policy"]["difficultyBySpecies"] = {}
        for i, unit in enumerate(self.battle["units"]):
            drops.record_finish(self.battle, dict(id="a"), unit, i, ("ATTACK", "SKILL")[i], 3, None)
        with patch("app.postgres_game_combat.settlement_draw") as stream:
            stream.return_value.side_effect = [0, 0, 4999, 5000, 0, 0, 9999, 0]
            result = loot(self.battle, "SURRENDER")
        self.assertEqual(result["lostMaterials"], [dict(materialId="hide", quantity=2)])
        self.assertEqual(result["materials"], [dict(materialId="hide", quantity=2)])
        self.assertEqual([(n, pid, lost) for _, n, pid, lost in drops.distribution(self.battle)],
                         [(1, "a", True), (2, "z", False), (3, "a", False), (4, "z", True)])
        self.battle["worldDropRecipients"] = dict(hide=["support", "a"])
        origin, = drops.support_origins(self.battle, "support")
        self.assertEqual((origin["unitId"], origin["itemSequences"], origin["preservation"]), ("x", [2], "intact"))
        self.battle["worldBattleActors"] = ["a"]
        drops.grant(self.data, self.battle, "a", [dict(materialId="hide", quantity=1)], 42)
        sample = self.data["worldResearchEvidence"]["wolf"]
        self.assertEqual(sample["sample"]["itemSequence"], 3)
        self.assertNotIn("undamaged", sample)

    def test_retry_replays_loss_and_support_without_advancing_combat_random(self):
        from copy import deepcopy
        from app.battle_settlement_random import ESCAPE_HEALTH, SUPPORT, settlement_draw
        from app.postgres_game_combat import loot

        self.battle.update(damageRandom=dict(seed="ab" * 32, counter=12), drops=dict(coins=1, materials=[
            dict(materialId="hide", chanceBasisPoints=10000, minimum=10, maximum=20)
        ]))
        self.battle["dissectionSnapshot"]["policy"]["difficultyBySpecies"] = {}
        for i, unit in enumerate(self.battle["units"]):
            drops.record_finish(self.battle, dict(id="hero"), unit, i, "ATTACK", 3, None)

        def attempt():
            battle = deepcopy(self.battle)
            result = loot(battle, "SURRENDER")
            support = settlement_draw(battle, SUPPORT, self.fail)
            dice = [support(10) for _ in range(result["materials"][0]["quantity"])]
            health = [settlement_draw(battle, ESCAPE_HEALTH, self.fail, player_id=pid)(100)
                      for pid in ("a", "b")]
            self.assertEqual(battle["damageRandom"], self.battle["damageRandom"])
            return battle["lootRolls"], result, dice, health

        original = attempt()
        self.assertTrue(original[1]["lostMaterials"])
        self.assertTrue(original[2])
        self.assertEqual(attempt(), original)

    def test_distinct_samples_keep_their_uses_after_material_consumption(self):
        from app.domain import world_research

        for key, quality in (("bristle", "damaged"), ("hide", "normal"), ("fur", "intact"), ("fang", "normal")):
            self.battle["lootRolls"].append(dict(unitId="x", speciesId="wolf", materialId=key,
                                                quantity=1, preservation=quality))
        materials = [dict(materialId=row["materialId"], quantity=1) for row in self.battle["lootRolls"]]
        drops.grant(self.data, self.battle, "hero", materials, 42)
        raw_stock.consume(self.data, "fang", 1)
        note, = world_research.notebook(self.data)
        self.assertEqual(note["sampleMaterials"], ["fang", "fur", "hide"])
        self.assertIn("bristle", note["materials"])
        self.assertNotIn("battleId", str(note))

    def test_previous_samples_and_city_grade_limits(self):
        from app.application.world_research_uses import add_processing
        from app.domain import world_research

        record = dict(sample=dict(materialId="moth-dust"), undamaged=dict(materialId="protein-jelly"),
                      receivedMaterials={"rabbit-fiber": dict(unitId="x")})
        notes = world_research.notebook(dict(worldResearchEvidence=dict(wolf=record)))
        fields = {city: dict(facilities=[dict(facilityId=city+"-workshop")])
                  for city in ("iseulon", "reedhaven")}
        add_processing(notes, fields)
        self.assertEqual(notes[0]["sampleMaterials"], ["moth-dust", "protein-jelly"])
        uses = notes[0]["processing"]
        self.assertEqual(len(uses), 3)
        medium, = [row for row in uses if row["inputQuantity"] == 5]
        self.assertEqual(medium["cities"], [dict(ko="reedhaven", en="reedhaven")])
        self.assertNotIn("processing", record)

    def test_recent_result_keeps_only_granted_quality_counts(self):
        from unittest.mock import patch
        from app.application import player_view

        self.battle[drops.FINISHES] = {}
        self.battle[drops.ROLLS] = [dict(materialId="fur", quantity=1, preservation=grade)
                                   for grade in ("normal", "intact")]
        result = dict(materials=[dict(materialId="fur", quantity=2)])
        recent = drops.solo_report(result, self.battle, "hero")
        with patch.object(player_view, "catalog", return_value=dict(materials={})):
            row, = player_view.report_loot(recent)["materials"]
            self.assertEqual(row["preservationCounts"], dict(normal=1, intact=1))
            self.assertNotIn("preservationCounts", result["materials"][0])
            recent["materials"][0]["preservationCounts"]["intact"] = 3
            self.assertNotIn("preservationCounts", player_view.report_loot(recent)["materials"][0])
