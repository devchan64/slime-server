from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase

from app.domain import raw_stock, world_delivery as delivery, world_guild, world_season

MONDAY = 313200
DAY = world_season.DAY


class DeliveryTests(TestCase):
    def setUp(self):
        self.data = dict(worldId="main", worldSeasonId="first", worldSeasonStartsAt=MONDAY,
                         worldSeasonPolicyVersion=1, openWorldOnly=True, playMode="WORLD_STORY", worldRawOwner="hero")
        self.order = SimpleNamespace(worldId="main", worldSeasonId="first", materialId="hide",
                                     preservation="normal", requestId="request")
        self.open(MONDAY)

    def open(self, now):
        board = delivery.open_board(self.data, now, ["hide"], ["shell"])
        self.order.day = board["day"]
        return board

    def add(self, count, **changes):
        raw_stock.credit(self.data, "hide", count, "battle", "fight", preservation="normal")
        row = self.data["rawMaterialBatches"]["hide"][-1]
        row.update(worldId="main", worldSeasonId="first", direct=True, firstRecipient="hero",
                   transferred=False, itemSequences=list(range(1, count+1)))
        row.update(changes)
        return row

    def test_two_batches_and_reserved_sequence(self):
        self.add(2, reservedQuantity=1)
        self.add(1, sourceId="second")
        self.assertEqual(delivery.submit(self.data, "hero", MONDAY, self.order), 1)
        record = next(iter(self.data["worldGuildLedger"]["deliveryDays"].values()))[self.order.day]
        self.assertEqual([row["itemSequences"] for row in record["sources"]], [[2], [1]])
        self.assertEqual(self.data["rawMaterialBatches"]["hide"][0]["itemSequences"], [1])

    def test_invalid_sources_cannot_complete_partial_delivery(self):
        self.add(1)
        for change in (dict(protected=True), dict(direct=False), dict(source="supportReward"),
                       dict(source="substituteHunt"), dict(worldSeasonId="old"), dict(firstRecipient="other"),
                       dict(transferred=True), dict(preservation="damaged"), dict(reservedQuantity=1)):
            self.add(1, **change)
        before = deepcopy(self.data)
        self.assertEqual(delivery.submit(self.data, "hero", MONDAY, self.order), 0)
        self.assertEqual(self.data, before)
        self.assertEqual(sum(row["deliveryQuantity"] for row in raw_stock.batches(self.data, "hide")), 1)

    def test_board_and_weekly_bonus(self):
        self.add(12)
        for offset, expected in ((0,1), (1,1), (2,4), (3,1), (7,1)):
            now = MONDAY + offset * DAY
            self.assertEqual(delivery.submit(self.data, "hero", now+DAY, self.order), 0)
            board = self.open(now)
            self.assertEqual(delivery.open_board(self.data, now, ["another"], []), board)
            self.assertEqual(delivery.submit(self.data, "hero", now, self.order), expected)
            self.assertEqual(delivery.submit(self.data, "hero", now, self.order), 0)
        self.assertEqual(world_guild.overview(self.data, now)["points"], 8)
        self.assertEqual(delivery.overview(self.data, "hero", now, {})["completedDays"], 1)

    def test_short_board_is_closed_and_season_change_invalidates_selection(self):
        self.add(2)
        now = MONDAY + DAY
        self.order.day = delivery.open_board(self.data, now, ["hide"], [])["day"]
        self.assertEqual(delivery.overview(self.data, "hero", now, {})["choices"], [])
        self.assertEqual(delivery.submit(self.data, "hero", now, self.order), 0)
        self.data.update(worldSeasonId="next")
        self.open(now)
        self.assertEqual(delivery.submit(self.data, "hero", now, self.order), 0)
