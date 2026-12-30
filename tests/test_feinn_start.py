"""전용 필드 캐릭터를 새로 만들 때만 시작 장비를 지급한다."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from app import postgres_game_inventory as inventory, postgres_game_players as players
from app.application import world_entry as entry
from app.rule_errors import RuleError


class FeinnStartTests(TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.origin = dict(mapId="sample", column=2, row=1)
        self.fields = {"sample": {"cells": {entry.point(self.origin)}}}
        self.pack = dict(places=[self.origin])
        self.creation = SimpleNamespace(nickname="페인", expectedVersion=0)

    def create(self, story):
        self.db.execute.return_value.fetchone.return_value = {"id": "player"}
        with (patch.object(entry.story_fields, "packs", return_value={story: self.pack}),
              patch.object(entry.field_story, "available", return_value=True),
              patch.object(entry, "refresh"), patch.object(entry, "history") as history):
            entry.create(self.db, "player", self.creation, self.fields, 1700000000,
                         field_book=story, account_primary=False)
        return history.call_count

    def grants(self):
        return {params[2]: params for (sql, params), _ in self.db.execute.call_args_list
                if "INSERT INTO game.equipment_instances" in sql}

    def test_feinn_equips_spear_and_shared_armor_without_sword_lesson(self):
        self.assertEqual(self.create("feinn"), 2)
        items = self.grants()
        self.assertEqual(set(items), {"training-spear", "training-armor"})
        self.assertTrue(items.keys().isdisjoint(entry.catalog()["craft"]))
        spear = items["training-spear"]
        self.assertEqual(spear[-2:], ("starter-main_hand:player", "main_hand"))
        self.assertEqual(spear[4].obj["name"], "훈련용 장창")
        self.assertEqual(spear[4].obj["category"], "spear")
        self.assertEqual(spear[5:7], (30, 30))
        armor = items["training-armor"]
        self.assertEqual(armor[-2:], ("starter-body:player", "body"))
        self.assertEqual(armor[4].obj, entry.initial()["starterEquipment"]["training-armor"])
        self.assertEqual(armor[5:7], (30, 30))
        self.assertEqual(entry.initial()["equipment"]["main_hand"], "training-longsword")

    def test_saenyeok_does_not_inherit_feinn_or_garam_equipment(self):
        self.assertEqual(self.create("saenyeok"), 0)
        self.assertEqual(self.grants(), {})

    def test_reequip_spear_without_longsword_technique(self):
        self.create("feinn")
        spear = self.grants()["training-spear"]
        target = dict(origin_contract_id=spear[-2], state_version=2, equipped_slot=None,
                      reservation_id=None, current_durability=30, definition_snapshot=spear[4].obj)
        player = dict(id="player", data=dict(skills={"physical_activity": 1}))
        body = SimpleNamespace(slot="main_hand", instanceId=spear[0], expectedInstanceVersion=2, requestId="equip")
        self.db.execute.return_value.fetchone.return_value = None
        with (patch.object(inventory, "owned", return_value=target),
              patch.object(inventory, "change") as change, patch.object(inventory, "refresh")):
            inventory.equip(self.db, player, body, 1700000001)
        change.assert_called_once_with(self.db, target, "EQUIPPED", "equip", 1700000001, equipped_slot="main_hand")

    def test_failed_creation_cannot_grant_equipment(self):
        self.db.execute.return_value.fetchone.side_effect = [{"id": "channel"}, None]
        with self.assertRaises(RuleError) as error:
            self.create("feinn")
        self.assertEqual(error.exception.code, entry.rule_codes.PLAYER_EXISTS)
        self.assertEqual(self.grants(), {})

    def test_reselect_existing_feinn_preserves_items(self):
        player = dict(id="player", active=False, data=dict(achievementSeasonId="feinn"))
        selection = SimpleNamespace(seasonId="feinn", nickname=None)
        with patch.object(entry, "create") as create:
            selected = players.select_owned_character(self.db, {}, player, [player], selection, None)
        self.assertIs(selected, player)
        create.assert_not_called()
        self.db.execute.assert_not_called()
