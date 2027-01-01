from unittest import TestCase

from app.domain import world_guild as guild, world_season

MONDAY = 313200
DAY = world_season.DAY


class WorldGuildTests(TestCase):
    def setUp(self):
        self.data = dict(worldId="sample", worldSeasonId="first", worldSeasonStartsAt=MONDAY,
                         worldSeasonPolicyVersion=1)

    def test_region_reports_are_independent_of_weekly_caps_and_survive_renewal(self):
        self.data.update(playMode="WORLD_STORY", openWorldOnly=True)
        for index, region in enumerate(("lake", "forest", "hill", "mine")):
            now = MONDAY + (index // 2)*DAY
            guild.record_survey(self.data, now, str(index), region)
        self.assertEqual(guild.overview(self.data, now)["points"], 1)
        self.assertEqual(guild.report_region(self.data, "unknown", now), 0)
        for region in ("lake", "forest", "hill", "mine"):
            self.assertEqual(guild.report_region(self.data, region, now), 1)
            self.assertEqual(guild.report_region(self.data, region, now), 0)
        self.assertEqual(guild.overview(self.data, now)["points"], 5)
        end = MONDAY + world_season.DURATION
        self.data.update(worldSeasonId="next", worldSeasonStartsAt=end)
        guild.record_survey(self.data, end, "new", "lake")
        self.assertEqual(guild.report_region(self.data, "lake", end), 0)
        self.assertEqual(guild.overview(self.data, end)["points"], 0)

    def test_korean_midnight_and_weekly_reset(self):
        for index, (elapsed, earned) in enumerate(((0, 0), (DAY-1, 0), (DAY, 1), (DAY*7-1, 0), (DAY*7, 0))):
            self.assertEqual(guild.record_survey(self.data, MONDAY+elapsed, str(index), "lake"), earned)
        view = guild.overview(self.data, MONDAY+DAY*7)
        self.assertEqual(view["surveyDays"], ["1970-01-12"])
        self.assertEqual(view["weekEndsAt"], MONDAY+DAY*14)
        self.assertEqual((view["remainingDays"], view["points"]), (1, 1))
        self.assertEqual(len(view["awards"]), 1)

    def test_unfinished_days_do_not_cross_seasons(self):
        end = MONDAY + world_season.DURATION
        guild.record_survey(self.data, end-1, "last", "lake")
        self.assertIsNone(guild.overview(self.data, end)["remainingDays"])
        with self.assertRaises(ValueError):
            guild.record_survey(self.data, end, "late", "lake")
        self.data.update(worldSeasonId="second", worldSeasonStartsAt=end)
        self.assertEqual(guild.record_survey(self.data, end, "fresh", "lake"), 0)
        self.assertEqual(guild.overview(self.data, end)["remainingDays"], 1)

    def test_each_rank_requires_its_own_character_total(self):
        for points, rank in ((0,0),(9,0),(10,10),(29,10),(30,30),(70,70),(150,150)):
            ledger = guild.current_ledger(self.data)
            ledger["awards"] = {"entry": dict(points=points, earnedAt=MONDAY)}
            self.data["worldGuildLedger"] = ledger
            self.assertEqual(guild.overview(self.data, MONDAY)["rankAt"], rank)
        self.assertIsNone(guild.overview(self.data, MONDAY)["nextAt"])
        self.assertEqual(guild.overview(dict(self.data, worldId="other"), MONDAY)["points"], 0)

    def test_quest_giver_selects_only_guild_awards(self):
        from app.postgres_game_events.api import guild_quest_award
        from app.postgres_game_events.timed_event_records import (
            TIMED_EVENT_DEFINITION_CATALOG, TIMED_EVENT_DELIVERY_SECONDS,
        )
        self.data.update(playMode="WORLD_STORY", openWorldOnly=True)
        for definition in TIMED_EVENT_DEFINITION_CATALOG.events.values():
            offer_id = f"{definition.type}:one:{definition.eventId}"
            offer = dict(offerId=offer_id, playerId="hero", periodId="one", policyVersion=1,
                         definitionSnapshot=definition, startsAt=MONDAY, endsAt=MONDAY+DAY)
            deadline = MONDAY if definition.type == "random" else MONDAY+DAY
            row = dict(offerSnapshot=offer, acceptedAt=MONDAY, deliveryDeadline=deadline+TIMED_EVENT_DELIVERY_SECONDS,
                       completedAt=MONDAY+1, coinsGranted=definition.reward.moneyP,
                       consumedMaterials={item.itemId:item.quantity for item in definition.objective.items})
            for _ in range(2):
                guild_quest_award(None, dict(id="hero", data=self.data), offer_id, row, True, MONDAY+1)
        view = guild.overview(self.data, MONDAY+2)
        self.assertEqual(view["points"], 5)
        self.assertEqual([award["activity"] for award in view["awards"]], ["seasonGuildQuest"])

    def test_research_evidence_survives_criteria_changes_and_report_is_permanent(self):
        from app.domain import world_research as research
        self.data.update(openWorldOnly=True, playMode="WORLD_STORY")
        field = dict(species=dict(slime=dict(name="슬라임", englishName="Slime")),
                     drops=dict(slime=dict(materials=[dict(chanceBasisPoints=1)])))
        for source in ("one", "two"):
            research.observe(self.data, field, "slime", "meadow", source, MONDAY, monster=dict(worldMutation="harden"))
            field["drops"]["slime"]["materials"] = []
        entry = self.data["worldResearchEvidence"]["slime"]
        self.assertEqual(entry["observation"]["sourceId"], "one")
        entry.update(engagement=dict(battleId="a"), kill=dict(battleId="a"))
        self.assertEqual(guild.report_research(self.data, "slime", MONDAY), 0)
        view, = research.notebook(self.data)
        self.assertFalse(view["complete"])
        self.assertEqual(view["mutations"], ["harden"])
        self.assertEqual(view["confirmed"], ["observation", "engagement", "kill"])
        entry.update(sample=dict(battleId="b"))
        self.assertEqual(guild.report_research(self.data, "slime", MONDAY), 1)
        end = MONDAY + world_season.DURATION
        self.data.update(worldSeasonId="second", worldSeasonStartsAt=end)
        self.assertEqual(guild.report_research(self.data, "slime", end), 0)
        self.assertEqual(guild.overview(self.data, end)["points"], 0)
        self.assertEqual(research.notebook(self.data)[0]["reportedAt"], MONDAY)

    def test_combat_only_species_uses_catalog_name_without_disclosing_habitat(self):
        from app.domain import world_research as research

        record = dict(engagement=dict(battleId="fight"), kill=dict(battleId="fight"))
        self.data.update(worldResearchEvidence=dict(beetle=record))
        fields = dict(town={}, marsh=dict(species=dict(beetle=dict(name="딱정벌레", englishName="Beetle"))))
        entry, = research.notebook(self.data, fields=fields)
        self.assertEqual(entry["nameTranslations"], dict(ko="딱정벌레", en="Beetle"))
        self.assertIsNone(entry["mapId"])
        self.assertIsNone(entry["mapNames"])
        self.assertEqual(entry["confirmed"], ["engagement", "kill"])
        self.assertNotIn("observation", record)
        self.assertEqual(research.notebook(self.data)[0]["nameTranslations"]["ko"], "beetle")
        record["nameTranslations"] = dict(ko="관찰명", en="Observed")
        self.assertEqual(research.notebook(self.data, fields=fields)[0]["nameTranslations"], record["nameTranslations"])

    def test_species_without_drops_does_not_require_sample(self):
        from app.domain import world_research as research
        field = dict(drops=dict(bird=dict(materials=[])))
        research.observe(self.data, field, "bird", "meadow", "source", MONDAY)
        self.assertEqual(research.notebook(self.data), [])
        self.data.update(openWorldOnly=True, playMode="WORLD_STORY")
        research.observe(self.data, field, "bird", "meadow", "source", MONDAY)
        entry = self.data["worldResearchEvidence"]["bird"]
        entry.update(engagement=dict(battleId="a"), kill=dict(battleId="a"))
        self.assertTrue(research.complete(entry))

    def test_benefits_capacity_title_and_reset(self):
        from app.domain import world_guild_benefits as benefits

        self.data.update(playMode="WORLD_STORY", openWorldOnly=True)
        ledger = guild.current_ledger(self.data)
        self.data[guild.LEDGER] = ledger
        for points, limit in ((9, 0), (10, 1), (29, 1), (30, 3), (69, 3), (70, 3), (149, 3), (150, 3)):
            ledger["awards"]["prior"] = dict(points=points, earnedAt=MONDAY)
            view = benefits.overview(self.data, MONDAY, {})
            self.assertEqual(view["limit"], limit)
            self.assertEqual(view["regions"] is not None, points >= 70)
            self.assertEqual(benefits.configure(self.data, MONDAY, ["ready"], True), points >= 150)
            self.assertEqual(benefits.configure(self.data, MONDAY, ["local"], False), limit >= 1)
            self.assertEqual(benefits.configure(self.data, MONDAY, ["ready", "season"], False), limit >= 2)
        self.assertTrue(benefits.configure(self.data, MONDAY, ["local"], True))
        for invalid in (["fake"], ["ready", "ready"], ["main", "season", "random", "local"]):
            self.assertFalse(benefits.configure(self.data, MONDAY, invalid, False))
        self.assertEqual(benefits.overview(self.data, MONDAY, {})["preferences"], ["local"])
        end = MONDAY + world_season.DURATION
        self.assertFalse(benefits.overview(self.data, end, {})["showTitle"])
        self.data.update(worldSeasonId="new", worldSeasonStartsAt=end)
        self.assertEqual(benefits.overview(self.data, end, {})["preferences"], [])

    def test_region_totals_count_only_unique_guild_quests(self):
        from app.domain import world_guild_benefits as benefits

        self.data.update(playMode="WORLD_STORY", openWorldOnly=True)
        for index, city in enumerate(("lake", "lake", "hill", None)):
            for _ in range(2):
                guild.record_quest(self.data, MONDAY, str(index), seasonal=index == 1, city_id=city)
        ledger = guild.current_ledger(self.data)
        ledger["awards"]["extra"] = dict(activity="weeklySurvey", points=70, earnedAt=MONDAY)
        rows = benefits.overview(self.data, MONDAY, {})["regions"]
        self.assertEqual([(r["mapId"], r["completed"], r["points"]) for r in rows],
                         [(None, 1, 2), ("hill", 1, 2), ("lake", 2, 7)])
