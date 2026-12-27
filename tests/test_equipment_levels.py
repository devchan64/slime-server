"""수령 시점의 장비 레벨과 수령 완료 계약의 호환 조회를 검증한다."""

import json
import sqlite3
from unittest import TestCase
from unittest.mock import MagicMock, patch

from app import postgres_game_workshop as workshop
from app.application.inventory_queries import EQUIPMENT_PAGE, EQUIPPED_ITEMS
from app.postgres_game_inventory import display
from app.production_catalog import crafted_equipment_level


class EquipmentLevelTests(TestCase):
    def setUp(self):
        self.spec = dict(name="연습검", englishName="Practice sword", description="연습용",
                         slot="main_hand", version=1, category="longsword", weightG=500,
                         maxDurability=20, statBonus=dict(attackFlat=5, defenseFlat=0))
        self.result = dict(productId="sword", usage="equipment", itemLevel=2,
                           performanceVersion=3, quality={"numerator": 5}, performance={})
        self.row = dict(id="instance", definition_id="sword", definition_version=1,
                        definition_snapshot=self.spec, current_durability=10, max_durability=20,
                        state_version=1, equipped_slot="main_hand", reservation_id=None)

    def test_claim_preserves_pair_without_changing_quote_or_exposing_quality(self):
        for level in (1, 2):
            with self.subTest(level=level):
                quote = dict(definition=self.spec, targetId="sword", productionResult=dict(self.result, itemLevel=level))
                db = MagicMock()
                db.execute.return_value.fetchone.return_value = dict(claimed_at=None, ready_at=1, definition_id="sword")
                with patch.object(workshop, "verified_quote", return_value=quote), patch.object(workshop, "history"):
                    workshop.claim(db, dict(id="owner", data={}), workshop.CRAFT, "contract", 2)
                saved = db.execute.call_args_list[1].args[1][4].obj
                self.assertEqual(saved, dict(self.spec, itemLevel=level, performanceVersion=3))
                self.assertNotIn("itemLevel", self.spec)
                item = display(dict(self.row, definition_snapshot=saved, craft_result=self.result))
                self.assertEqual((item["itemLevel"], item["performanceVersion"]), (level, 3))
                self.assertFalse({"quality", "performance", "productionResult"} & item.keys())

    def test_invalid_or_unrelated_results_never_assign_a_level(self):
        for change in [dict(itemLevel=True), dict(itemLevel=3), dict(performanceVersion=0),
                       dict(performanceVersion=None), dict(productId="other"), dict(usage="material")]:
            self.assertEqual(crafted_equipment_level(dict(self.result, **change), "sword"), {})
        item = display(self.row)
        self.assertNotIn("itemLevel", item)
        self.assertNotIn("performanceVersion", item)

    def test_existing_items_use_only_their_own_claimed_contract_on_both_views(self):
        # 메모리 DB에서 조인 조건을 실행한다. SQLite의 JSON 추출 결과는 문자열이다.
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            ATTACH DATABASE ':memory:' AS game;
            CREATE TABLE game.equipment_instances(
                id, owner_player_id, definition_id, origin_contract_id, equipped_slot, retired_at);
            CREATE TABLE game.equipment_craft_contracts(
                id, owner_player_id, definition_id, instance_id, claimed_at, quote);
            INSERT INTO game.equipment_instances VALUES ('instance','owner','sword','contract','main_hand',NULL);
        """)
        valid = dict(id="contract", owner="owner", product="sword", instance="instance", claimed=1)
        for change in [{}, dict(id="other"), dict(owner="other"), dict(product="other"),
                       dict(instance="other"), dict(claimed=None)]:
            db.execute("DELETE FROM game.equipment_craft_contracts")
            db.execute("INSERT INTO game.equipment_craft_contracts VALUES (?,?,?,?,?,?)",
                       (*dict(valid, **change).values(), json.dumps(dict(productionResult=self.result))))
            for query, args in [(EQUIPMENT_PAGE, ("owner", "")), (EQUIPPED_ITEMS, ("owner",))]:
                rows = db.execute(query.replace("%s", "?"), args).fetchall()
                self.assertEqual(len(rows), 1)
                result = json.loads(rows[0]["craft_result"] or "null")
                item = display(dict(self.row, craft_result=result))
                self.assertEqual((item.get("itemLevel"), item.get("performanceVersion")),
                                 (None, None) if change else (2, 3))
