"""공개 실행본과 실제 사냥 정산·길드·서점·성장 명령을 이어서 확인한다."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from app.application.battle_turn import grant_result
from app.story_first_hunt import ensure_practice_fiber
from uuid import uuid4

from app.application.world_entry import initial
from app.postgres_game_achievements import settle_battle
from app.postgres_game_economy import card_command
from app.postgres_game_events.guild_training import process_guild_training
from app.postgres_game_progression import grow_skill
from app.postgres_game_story import act, release, view
from app.rule_errors import RuleError
from app.story_engine import StoryPlaybackState


class FirstEscortTests(TestCase):
    def setUp(self):
        scene = "CS-GARAM-SC0003"
        graph = release()[1][scene]
        state = StoryPlaybackState(scene, graph.digest, "doyunWalk", sequence=6)
        data = deepcopy(initial())
        data.update(name="가람", achievementSeasonId="initial", achievements={}, seasonalAchievements={}, mode="FIELD", version=1,
                    cpGeneral=data["cp"], cpSeasonal=0, skillGrowthBaselines=data["skills"].copy(),
                    garamPlayback=dict(sceneId=scene, checkpoint=state.save_story_checkpoint()),
                    citizenships=[dict(playerId="p", cityId="iseulon", source="initial", startsAt=0, expiresAt=9999)])
        data.update(hp=6, equipmentLoadout=dict(version=1, slots={}))
        # 지급 검이 없는 경우에도 검술 수업과 회복, 이후 호위 진행을 확인한다.
        self.db = Mock()
        self.db.execute.return_value.fetchone.return_value = None
        self.player = dict(id="p", data=data)
        self.move("meadow", 17, 9)
        self.submit("doyunWalk")

    @property
    def data(self):
        return self.player["data"]

    def move(self, name, x, y):
        self.data.update(lastMapId=name, position=dict(column=x, row=y))

    def submit(self, step, previous=None):
        projected = view(self.data)
        self.assertEqual(projected["stepId"], step)
        body = previous or SimpleNamespace(requestId=str(uuid4()), action=projected["action"],
                                           stepRequestId=projected["requestId"])
        act(self.db, self.player, dict(name=self.data["lastMapId"]), body, 20)
        self.player = json.loads(json.dumps(self.player))
        return body

    def battle(self, species, skill):
        settle_battle(self.data, "p", dict(id=str(uuid4()), units=[dict(side="enemy", hp=0, appearance=species)],
                                           skillUses={"p": {skill: 1}}), 10)

    def card(self, key, shop=None):
        body = SimpleNamespace(requestId=str(uuid4()), priceP=150, definitionVersion=2)
        card_command(None, self.player, body, key, shop, 30)

    def deliver(self):
        for trail, x, y in (("crawlerTrail", 9, 6), ("slimeTrail", 10, 3)):
            if view(self.data)["stepId"] == trail:
                self.move("meadow", x, y)
                self.submit(trail)
        self.move("meadow", 16, 0)
        self.submit("road")
        with self.assertRaises(RuleError):
            self.submit("delivery")
        self.assertEqual(self.data["coins"], 0)
        self.move("iseulon", 14, 29)
        request = self.submit("delivery")
        self.assertEqual(self.data["coins"], 150)
        with self.assertRaises(RuleError):
            self.submit("payment", request)
        self.assertEqual(self.data["coins"], 150)
        self.submit("payment")

    def test_slime_retry_hint_tracks_inventory_without_blocking_departure(self):
        self.submit("start")
        self.battle("reed-crawler", "physical_activity")
        self.submit("crawlerTrail")
        self.assertEqual(self.data["hp"], 10)
        self.battle("slime", "longsword_technique")
        self.assertIn("더 사냥", view(self.data)["objective"])
        self.data["materials"] = {"protein-jelly": 1}
        self.assertNotIn("더 사냥", view(self.data)["objective"])
        self.data["materials"].clear()
        self.submit("slimeTrail")
        self.assertIn("단백질젤리", view(self.data)["objective"])
        self.data["skills"]["monster_dissection"] = 0
        self.assertNotIn("단백질젤리", view(self.data)["objective"])

    def test_learning_at_maximum_price(self):
        self.submit("start")
        self.battle("reed-crawler", "physical_activity")
        self.submit("crawlerTrail")
        self.battle("slime", "longsword_technique")
        self.assertEqual(self.data["sp"], 4)
        self.data["materials"] = {"protein-jelly": 1}
        self.deliver()
        self.submit("jelly")
        self.move("iseulon", 12, 13)
        self.submit("guild")
        for complete in (False, True):
            process_guild_training(self.data, "p", "iseulon-guild", "iseulon-registrar",
                                   self.data["citizenships"], 21 + int(complete), complete_training_requested=complete)
        self.card("monster-dissection-card")
        self.assertEqual(self.data["skills"]["monster_dissection"], 0)
        self.submit("training")
        self.submit("lesson")
        self.submit("detour")
        self.move("iseulon", 23, 15)
        self.submit("shop")
        with patch("app.postgres_game_economy.city_rate", return_value=30000):
            self.card("monster-lore-card", "iseulon-bookshop")
        self.assertEqual(self.data["coins"], 1)
        with self.assertRaises(RuleError):
            self.card("monster-lore-card")
        for _ in range(2):
            grow_skill(self.data, "literacy")
        self.card("monster-lore-card")
        grow_skill(self.data, "monster_lore")
        self.assertEqual(self.data["sp"], 0)
        self.submit("study")
        self.move("meadow", 16, 11)
        self.submit("rabbit")
        self.battle("field-rabbit", "physical_activity")
        self.submit("hunt")
        self.submit("return")
        grow_skill(self.data, "monster_dissection")
        self.submit("grow")
        self.assertEqual(self.data["sp"], 0)
        self.assertEqual([self.data["skills"][k] for k in ("literacy", "monster_lore", "monster_dissection")],
                         [3, 1, 1])
        self.move("meadow", 16, 17)
        self.submit("step-06")
        self.submit("end")
        self.assertEqual(view(self.data)["sceneId"], "CS-GARAM-SC0004")

    def test_practice_fiber_is_personal_and_only_on_first_win(self):
        self.data["hp"] = 10
        self.data["skills"]["monster_dissection"] = 0
        self.data["garamPlayback"]["firstEscort"] = dict(stop="hunt", newHunt=True)
        self.move("meadow", 16, 11)
        for attempt in range(2):
            battle = dict(id=str(uuid4()), mapId="meadow", skillUses={},
                          units=[dict(side="enemy", hp=0, appearance="field-rabbit", id="rabbit")])
            result = dict(coins=0, materials=[])
            grant_result(Mock(), self.player, {}, dict(id="spawn"), battle, "WIN", result, 20 + attempt)
            expected = [] if attempt else [dict(materialId="rabbit-fiber", quantity=1)]
            self.assertEqual(self.data["lastResult"]["materials"], expected)
            self.assertEqual(self.data["materials"]["rabbit-fiber"], 1)

    def test_practice_fiber_keeps_normal_drops_and_excludes_other_hunts(self):
        progress = self.data["garamPlayback"]["firstEscort"] = dict(stop="hunt", newHunt=True)
        items = []
        ensure_practice_fiber(self.data, {"field-rabbit"}, items)
        self.data["skills"]["monster_dissection"] = 0
        ensure_practice_fiber(self.data, {"slime"}, items)
        progress["newHunt"] = False
        ensure_practice_fiber(self.data, {"field-rabbit"}, items)
        progress.update(stop="grow", newHunt=True)
        ensure_practice_fiber(self.data, {"field-rabbit"}, items)
        self.assertEqual(items, [])
        progress["stop"] = "hunt"
        for quantity in (1, 2):
            items = [dict(materialId="rabbit-fiber", quantity=quantity)]
            ensure_practice_fiber(self.data, {"field-rabbit"}, items)
            self.assertEqual(items, [dict(materialId="rabbit-fiber", quantity=quantity)])

    def test_no_materials_no_fake_lesson(self):
        self.submit("start")
        self.deliver()
        self.move("iseulon", 12, 13)
        self.assertNotIn("readingTurns", view(self.data))
        self.submit("guild")
        self.submit("training")
        self.submit("detour")
        self.move("iseulon", 23, 15)
        self.submit("shop")
        self.submit("study")
        self.move("meadow", 16, 11)
        self.submit("rabbit")
        self.submit("hunt")
        self.assertEqual(view(self.data)["stepId"], "step-06")
        self.assertEqual(self.data["coins"], 150)
        self.assertNotIn("monster_lore", self.data["skills"])

    def test_previously_trained(self):
        self.data["skills"].update(monster_lore=1, monster_dissection=1)
        self.submit("start")
        self.deliver()
        self.assertEqual(view(self.data)["stepId"], "rabbit")

    def test_dev_copy_and_previous_tower_checkpoint(self):
        from app.story_first_hunt import PASSAGES
        tower = release()[0]["scenes"]["CS-GARAM-SC0003"]["bindings"]["narration"]["step-06"]
        lines = deepcopy(sum(PASSAGES.values(), [])) + tower
        lines[0]["text"] = "편집 중인 첫 줄"
        row = dict(title="등을 맡기는 전투", step=dict(op="arrive"), turns=lines)
        with patch("app.dev_story.current_copy", return_value=row):
            self.assertEqual(view(self.data)["readingTurns"][0]["line"], "편집 중인 첫 줄")
            self.assertEqual(len(view(self.data)["readingTurns"]), 7)
            lines.insert(0, lines[0])
            self.assertEqual(view(self.data)["readingTurns"][0]["line"], PASSAGES["start"][0]["text"])
            del self.data["garamPlayback"]["firstEscort"]
            self.assertEqual([item["line"] for item in view(self.data)["readingTurns"]],
                             [item["text"] for item in tower])
            self.move("meadow", 16, 17)
            self.submit("step-06")
            self.assertEqual(self.data["coins"], 0)
