from unittest import TestCase

from app.domain import world_guild as guild, world_season

MONDAY = 313200
DAY = world_season.DAY


class WorldGuildTests(TestCase):
    def setUp(self):
        self.data = dict(worldId="sample", worldSeasonId="first", worldSeasonStartsAt=MONDAY,
                         worldSeasonPolicyVersion=1)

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
