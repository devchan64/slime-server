"""발행 원고나 특정 캐릭터에 의존하지 않는 필드 이야기 계약."""
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app import field_story, postgres_game_story, story_fields, story_companions
from app.story_engine.runtime import Context
from app.domain import game_states
from app.rule_errors import RuleError


class FieldStoryTest(TestCase):
    def test_optional_origin_only_guides_nearby_saves_back(self):
        places = [dict(mapId="ridge", column=5, row=7), dict(mapId="dream", column=2, row=2)]
        scene = dict(destination=1, stayAtOrigin=0)
        for location, x, y, expected in [
            ("ridge", 5, 7, 0), ("ridge", 4, 7, 0), ("ridge", 5, 8, 0),
            ("ridge", 4, 8, 1), ("ridge", 3, 7, 1), ("dream", 5, 7, 1),
        ]:
            data = dict(lastMapId=location, position=dict(column=x, row=y))
            before = deepcopy(data)
            self.assertEqual(field_story.destination_place(data, scene, places, 0), expected)
            self.assertEqual(field_story.destination_place(data, dict(destination=1), places, 0), 1)
            self.assertEqual(data, before)


    def test_dialogue_picture_applies_only_to_its_line(self):
        line = dict(speaker="화자", text="대사")
        expected = dict(actor="화자", text="대사")
        self.assertEqual(field_story.dialogue_line(dict(line, picture="text-only")),
                         dict(expected, textOnly=True))
        self.assertEqual(field_story.dialogue_line(line), expected)

    def setUp(self):
        self.pack = dict(fields={"sample": dict(names={"ko": "표본"})},
                         places=[dict(mapId="sample", column=2, row=1)],
                         battleStats={"sample-animal": dict(hp=5, attack=2, defense=0)})
        self.book = dict(revision="test", initial=[], items={}, skills={}, decisions=[],
                         atlas=dict(start=0, places=[dict(name="표본")]),
                         routes=[dict(choices=[], scenes=["first"])],
                         scenes=dict(first=dict(title="장면",chapter="장",lines=[dict(text="동행")],
                                                enemy="상대",species="sample-animal",party=["동료"])))
        self.data = dict(characterStoryId="sample-story",lastMapId="sample",position=dict(column=1,row=1))
        self.field = dict(name="sample",species={"sample-animal":{}})
        self.enterContext(patch.object(story_fields,"packs",return_value={"sample-story":self.pack}))
        self.enterContext(patch.object(field_story,"release",return_value=self.book))

    def test_scene_text_only_preserves_input_and_does_not_hide_next_picture(self):
        self.data["position"]["column"] = 2
        scene = self.book["scenes"]["first"]
        with patch.object(field_story.field_story_art, "illustration", return_value={"url": "sample"}):
            before = field_story.view(self.data)
            scene["picture"] = "text-only"
            hidden = field_story.view(self.data)
            self.assertTrue(hidden.pop("textOnly"))
            self.assertNotIn("illustration", hidden)
            before.pop("illustration")
            self.assertEqual(hidden, before)
            del scene["picture"]
            self.assertEqual(field_story.view(self.data)["illustration"], {"url": "sample"})

    def action(self, name):
        step = field_story.view(self.data)
        body = SimpleNamespace(action=name,stepRequestId=step["requestId"])
        return self.execute(body)

    def execute(self, body):
        context = Context(player=dict(data=self.data), field=self.field, now=0, fields={})
        return postgres_game_story._execute_dedicated_story(context, body)

    def test_narration_update_preserves_request_until_success(self):
        self.data["position"]["column"] = 2
        self.data["fieldStoryProgress"] = {"sample-story": field_story.story.initial(self.book)}
        before = deepcopy(self.data)
        original = field_story.view(self.data)["requestId"]
        self.book["revision"] = "next"
        for invalid in (None, "test", ["other"], {"test": True}):
            self.book["compatibleProgressRevisions"] = invalid
            with self.assertRaises(RuleError):
                field_story.context(self.data)
        self.book["compatibleProgressRevisions"] = ["test"]
        self.assertEqual(field_story.view(self.data)["requestId"], original)
        with self.assertRaises(RuleError):
            self.action("invalid")
        self.assertEqual(self.data, before)
        self.action("join")
        self.assertEqual(self.data["fieldStoryProgress"]["sample-story"]["revision"], "next")
        self.assertNotEqual(field_story.view(self.data)["requestId"], original)

    def test_art_is_scoped_to_story_and_arrival(self):
        lock = dict(assets={"picture": dict(sha256="abc")},
                    bindings={"sample-story": {"first": "picture"}})
        with patch.object(field_story.field_story_art, "current", return_value=lock):
            self.assertNotIn("illustration", field_story.view(self.data))
            self.data["position"]["column"] = 2
            self.assertEqual(field_story.view(self.data)["illustration"],
                             dict(url="/v1/game/story/illustrations/picture?sha256=abc", alt="장면"))
            lock["bindings"] = {"other": {"first": "picture"}}
            self.assertNotIn("illustration", field_story.view(self.data))

    def test_no_teleport_or_cross_story_access(self):
        self.assertTrue(story_fields.belongs_to_story(self.data,"sample"))
        self.assertFalse(story_fields.belongs_to_story(dict(openWorldOnly=True),"sample"))
        self.assertFalse(story_fields.belongs_to_story({},"sample"))
        step = field_story.view(self.data)
        self.assertTrue(step["traceTravel"])
        self.assertEqual(step["options"],[])
        with self.assertRaises(RuleError):
            self.action("join")
        self.assertNotIn(field_story.PROGRESS,self.data)

    def test_dedicated_exits_and_guard_centers_share_the_access_rule(self):
        node = dict(id="origin", connections=[dict(target="sample"), dict(target="meadow")],
                    guardCenters=[dict(cityId="sample"), dict(cityId="meadow")])
        original = deepcopy(node)
        for data, expected in ((self.data, "sample"), ({}, "meadow"), (dict(openWorldOnly=True), "meadow")):
            with self.subTest(data=data):
                view = field_story.visible_map(data, node)
                self.assertEqual(view["connections"], [dict(target=expected)])
                self.assertEqual(view["guardCenters"], [dict(cityId=expected)])
                self.assertEqual(node, original)

    def test_scene_battlefield_is_checked_against_arrival_map(self):
        from app.postgres_game_story import story_battlefield

        self.data["position"]["column"] = 2
        self.action("join")
        before = deepcopy(self.data)
        self.field["arenas"] = ["plain", "brook"]
        with patch("app.postgres_game_story.begin_battle") as begin:
            self.action("battle")
            self.assertNotIn("battlefieldId", begin.call_args.args[5])
            self.field["sceneArenas"] = {"first": "brook"}
            self.action("battle")
            encounter = begin.call_args.args[5]
            self.assertEqual(encounter["mapId"], "sample")
            self.assertEqual(encounter["battlefieldId"], "brook")
            with patch("app.postgres_game_story.arena") as arena:
                story_battlefield(self.field, encounter)
                arena.assert_called_once_with(self.field, "brook", fixed=True)
            self.field["arenas"] = ["plain"]
            with self.assertRaises(RuleError):
                story_battlefield(self.field, encounter)
        self.assertEqual(before, self.data)

    def test_battle_waits_for_matching_settlement_and_retries_after_loss(self):
        self.data["position"]["column"] = 2
        self.action("join")
        before = deepcopy(self.data)
        with self.assertRaises(RuleError):
            self.action("tactic:0")
        with patch("app.postgres_game_story.begin_battle", return_value={"battleId":"b"}) as begin:
            self.assertEqual(self.action("battle"),{"battleId":"b"})
            self.assertEqual(begin.call_args.args[5]["battleActor"],"sample-animal")
        self.assertEqual(before,self.data)
        battle = dict(id="b",storySceneId="first",storyRequest=field_story.view(self.data)["requestId"])
        self.data["battleId"]="b"
        field_story.finish(self.data,battle,game_states.BATTLE_LOSS)
        self.assertEqual(field_story.view(self.data)["stage"],"battle")
        with self.assertRaises(RuleError):
            field_story.finish(self.data,battle,game_states.BATTLE_WIN)
        battle["storyRequest"]=field_story.view(self.data)["requestId"]
        field_story.finish(self.data,battle,game_states.BATTLE_WIN)
        step=field_story.view(self.data)
        self.assertEqual(step["stage"],"read")
        self.assertEqual(step["traceJourney"]["captures"],1)
        with self.assertRaises(RuleError):
            field_story.finish(self.data,battle,game_states.BATTLE_WIN)
        self.action(step["options"][0]["id"])
        self.assertEqual(field_story.view(self.data)["status"],"COMPLETED")

    def test_join_freezes_automatic_combatant_and_preserves_defeat(self):
        self.pack.update(formations={"first": ["scout"]},
                         companions={"scout": dict(ko="동료", en="Scout", role="attacker", hp=12)})
        self.data["position"]["column"] = 2
        self.action("join")
        self.assertEqual(field_story.view(self.data)["companions"], [
            dict(id="scout", nameTranslations=dict(ko="동료", en="Scout"), role="attacker")
        ])
        with patch("app.postgres_game_story.begin_battle", return_value={"battleId": "b"}) as begin:
            self.action("battle")
        roster = begin.call_args.args[5]["storyBattleRoster"]
        self.pack["companions"]["scout"]["hp"] = 20
        self.assertEqual(roster[0]["hp"], 12)
        unit = story_companions.companion_unit("scout", dict(column=1, row=1), "attacker", member=roster[0])
        battle = dict(storySceneId="first", status="ACTIVE", storyBattleRoster=roster,
                      battlefield={}, units=[unit])
        self.assertEqual(story_companions.reserved_slots(battle), 1)
        self.assertTrue(story_companions.is_companion(unit, battle))
        unit.update(hp=0, ap=0)
        story_companions.restore_party(battle)
        story_companions.restore_party(battle)
        self.assertEqual(len(battle["units"]), 1)
        self.assertEqual((unit["hp"], unit["ap"], unit["maxHp"]), (0, 0, 12))
        self.assertTrue(unit["automaticPlay"])
        self.assertIsNone(unit["owner"])

    def test_invalid_formation_rejected(self):
        profile = dict(ko="동료", en="Scout", role="defender", hp=10)
        for ids, changes in [(["a", "a"], {}), (["missing"], {}), (["a"], dict(hp=0)),
                             (["a"], dict(role="unknown"))]:
            with self.subTest(ids=ids, changes=changes), self.assertRaises(RuleError):
                pack = dict(formations={"first": ids}, companions={"a": dict(profile, **changes)})
                story_companions.roster_for_join(pack, "first", ids)

    def test_saved_branch_keeps_reward_and_rejects_duplicate_actions_through_ending(self):
        self.data["position"]["column"] = 2
        self.book.update(
            decisions=["fork"], items={"key": "열쇠"},
            routes=[dict(choices=[branch], scenes=["fork", branch, "exit"]) for branch in ("left", "right")],
            scenes=dict(
                fork=dict(title="갈림길", chapter="장", lines=[], grants=["key"]),
                left=dict(title="왼쪽", chapter="장", lines=[]),
                right=dict(title="오른쪽", chapter="장", lines=[dict(text="도착")],
                           item="key", grants=["key"]),
                exit=dict(title="출구", chapter="장", variants=[[dict(text="서쪽")], [dict(text="동쪽")]]),
            ),
        )
        fork = field_story.view(self.data)
        self.action(fork["options"][1]["id"])
        self.data = json.loads(json.dumps(self.data))
        arrived = field_story.view(self.data)
        self.assertEqual((arrived["sceneId"], arrived["stage"], arrived["traceSamples"]),
                         ("right", "use", ["열쇠"]))
        self.assert_stale_action_rejected(fork, 1)
        self.action(arrived["options"][0]["id"])
        self.data = json.loads(json.dumps(self.data))
        reading = field_story.view(self.data)
        self.assertEqual(reading["stage"], "read")
        self.action(reading["options"][0]["id"])
        self.data = json.loads(json.dumps(self.data))
        last = field_story.view(self.data)
        # 두 장면 모두 같은 계속 버튼을 사용해도 이전 요청으로 엔딩을 확정할 수 없다.
        self.assertEqual(last["options"], reading["options"])
        self.assert_stale_action_rejected(reading)
        self.action(last["options"][0]["id"])
        self.data = json.loads(json.dumps(self.data))
        ending = field_story.view(self.data)
        self.assertEqual(ending["status"], "COMPLETED")
        self.assertEqual(ending["options"], [])
        self.assertEqual(ending["traceJourney"]["choices"], ["right"])
        self.assertTrue(ending["traceJourney"]["endingReached"])
        self.assertEqual(ending["traceSamples"], ["열쇠"])
        self.assertEqual(ending["traceLines"][0]["text"], "동쪽")
        self.assert_stale_action_rejected(last)

    def test_final_read_sets_world_points_once_across_reconnects(self):
        from app.application import world_points

        self.data["position"]["column"] = 2
        season = self.data["characterStoryId"]
        scenes = ["first", "second", "last"]
        self.book.update(
            routes=[dict(choices=[], scenes=scenes)],
            scenes={key: dict(title=key, chapter="장", lines=[dict(text=key)]) for key in scenes},
        )
        for _ in scenes[:-1]:
            self.action(field_story.view(self.data)["options"][0]["id"])
        last = field_story.view(self.data)
        self.assertFalse(last["traceJourney"]["endingReached"])
        self.assertEqual(world_points.extra_points(self.data, season), dict(cp=4, sp=4))
        self.action(last["options"][0]["id"])
        saved = deepcopy(self.data)
        for _ in range(2):
            self.data = json.loads(json.dumps(self.data))
            ending = field_story.view(self.data)
            self.assertTrue(ending["traceJourney"]["endingReached"])
            self.assertEqual(ending["traceLines"], last["traceLines"])
            self.assertIsNone(ending["requestId"])
            self.assertEqual(world_points.extra_points(self.data, season), dict(cp=5, sp=5))
            self.assert_stale_action_rejected(last)
            self.assertEqual(self.data, saved)

    def assert_stale_action_rejected(self, step, option_index=0):
        saved = deepcopy(self.data)
        body = SimpleNamespace(action=step["options"][option_index]["id"], stepRequestId=step["requestId"])
        with self.assertRaises(RuleError):
            self.execute(body)
        self.assertEqual(self.data, saved)

    def test_revision_mismatch_keeps_saved_state(self):
        self.data["position"]["column"]=2
        self.action("join")
        saved=deepcopy(self.data)
        self.book["revision"]="other"
        self.assertEqual(field_story.view(self.data)["status"],"CHECKPOINT_MISMATCH")
        self.assertEqual(self.data,saved)

class SceneArenaTest(TestCase):
    def test_scene_arenas_keep_source_and_default_and_reject_unknown(self):
        base = ["plain"]
        field = {"arenas": base}
        fields = {"town": {"arenas": base}, "bank": {"arenas": ["brook"]}}
        story_fields.bind_scene_arenas(field, {"sceneArenas": {"first": "brook", "second": "brook"}}, fields)
        self.assertEqual(field["arenas"], ["plain", "brook"])
        self.assertEqual(base, ["plain"])
        before = deepcopy(field)
        with self.assertRaises(ValueError):
            story_fields.bind_scene_arenas(field, {"sceneArenas": {"first": "unknown"}}, fields)
        self.assertEqual(field, before)

    def test_private_arena_is_fixed_only_and_cannot_shadow_shared_maps(self):
        fields = {"town": {"arenas": ["plain"]}}
        field = deepcopy(fields["town"])
        spec = {"sceneArenas": {"first": "bank"}, "storyBattlefields": {"bank": {"rows": 12}}}
        story_fields.bind_scene_arenas(field, spec, fields)
        self.assertEqual(field["arenas"], ["plain"])
        self.assertEqual(field["storyBattlefields"], spec["storyBattlefields"])
        for invalid in ("plain", "unused"):
            with self.assertRaises(ValueError):
                story_fields.bind_scene_arenas(field, dict(spec, storyBattlefields={invalid: {}}), fields)
        self.assertNotIn("storyBattlefields", fields["town"])


class MonsterLedgerTest(TestCase):
    def test_edit_changes_next_battle_only(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from app import story_monsters as monsters
        pack = dict(opponentLedger=True, battleStats={"a": dict(hp=5), "b": dict(hp=7)})
        field = dict(species={"a": {}, "b": {}})
        step = dict(sceneId="first", options=[{}])
        with TemporaryDirectory() as directory, patch.object(monsters, "ROOT", Path(directory)):
            path = Path(directory) / "sample-opponents-main.json"

            def publish(ids):
                path.write_text(json.dumps(dict(names={"a": "A", "b": "B"}, scenes={"first": ids})))

            publish(["a", "a"])
            monsters.label(pack, "sample", step)
            self.assertEqual(step["options"][0]["label"], "A ×2 전투 시작")
            previous = monsters.battle_enemies(monsters.encounter(pack, "sample", step, field))
            publish(["b", "a"])
            current = monsters.battle_enemies(monsters.encounter(pack, "sample", step, field))
            self.assertEqual([unit["battleActor"] for unit in previous], ["a", "a"])
            self.assertEqual([unit["battleActor"] for unit in current], ["b", "a"])
            self.assertIsNot(previous[0]["combatStats"], previous[1]["combatStats"])
            for bad in ([], ["unknown"], "a", [None]):
                publish(bad)
                with self.assertRaises(RuleError):
                    monsters.encounter(pack, "sample", step, field)
            publish(["b"])
            with self.assertRaises(RuleError):
                monsters.encounter(pack, "sample", step, dict(species={"a": {}}))
