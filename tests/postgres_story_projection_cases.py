"""DB 변경 없이 공개 대본의 실제 게임 응답을 확인한다."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from app.postgres_game_combat import public_battle, record_action
from app.postgres_game_spectating import public_view
from app.postgres_game_story import begin_battle, release
from app.story_confirmations import journal_scenes
from app.postgres_game_story import advance, finish_story_battle, view


class StoryProjectionTests(TestCase):
    def test_rest_rate_at_safe_boundary(self):
        from app.postgres_game_guild import rested
        field = dict(spawn=dict(startPoint=dict(column=0, row=0), safeRadius=2))
        for x, gain in [(2, 6), (3, 3)]:
            data = dict(attributes=dict(body=3), hp=1, fieldRestSettledAt=0,
                        position=dict(column=x, row=0), lastMapId="test")
            result = rested(data, dict(data=data, seen=60), 60, {"test": field})
            self.assertEqual(result["hp"], 1 + gain)

    def test_garam_objectives_and_encounters(self):
        data = {"achievementSeasonId": "initial"}
        completed, battles = [], []
        entry_verified = False
        for _ in range(10000):
            step = view(data)
            if step.get("beatIndex") == 0 and step["sceneId"] == "CS-GARAM-SC0027":
                entry_verified = True
                self.assertEqual(step["region"]["label"], "보호 면담 현장에 도착한다")
                self.assertEqual(step["region"]["position"]["mapId"], "stonewarm")
            if step["status"] == "COMPLETED":
                break
            event = {"WAIT_INPUT": "continue", "WAIT_ANIMATION": "shown",
                     "WAIT_BATTLE": "battle", "WAIT_CHOICE": "choice"}.get(step["status"], "approved")
            value = None
            if event == "battle":
                self.assertGreater(step["recommendedPower"], 0)
                self.assertNotIn("playerPower", step)
                hero = dict(data, attributes=dict(body=3, spirit=1), hp=1)
                self.assertEqual(view(hero)["playerPower"], 71)
                self.assertEqual(view(dict(hero, hp=20))["playerPower"], 71)
                self.assertTrue(step["objective"])
                battles.append(step["sceneId"])
                if step["sceneId"] == "CS-GARAM-SC0017":
                    names = dict(ko="갈대 여울", en="Reed Crossing")
                    fields = {"reed-crossing": dict(worldV2=dict(nameTranslations=names))}
                    projected = view(hero, fields)
                    self.assertEqual(projected["region"]["mapNameTranslations"], names)
                    self.assertEqual(projected["companions"][0]["role"], "defender")
                battle = dict(id="sample", storySceneId=step["sceneId"], storyRequest=step["requestId"])
                battle.update(turnId=3, units=[dict(id="hero", side="ally", hp=7),
                                               dict(id="enemy", side="enemy", hp=0)])
                record_action(battle, 0, "ATTACK", 1, damage=5)
                finish_story_battle(data, battle, "WIN", 100)
                final = data["lastResult"]["finalAction"]
                self.assertEqual(final["targetId"], "enemy")
                self.assertTrue(final["presentationHits"][0]["targetHealthDepleted"])
                self.assertEqual(data["lastResult"]["storySceneId"], step["sceneId"])
                self.assertEqual(data["lastResult"]["result"], "WIN")
                continue
            if event == "choice":
                value = step["options"][0]["id"]
            if step["op"] == "complete":
                self.assertNotIn("nextScene", step)
                self.assertEqual(step["releaseEnd"], step["sceneId"] == "CS-GARAM-SC0413")
                if step["sceneId"] == "CS-GARAM-SC0002":
                    self.assertIn("합류", step["objective"])
                completed.append(step["sceneId"])
            advance(data, event, value)
        self.assertEqual(step["status"], "COMPLETED")
        self.assertTrue(entry_verified)
        self.assertEqual(len(completed), 414)
        self.assertEqual(len(battles), 167)
        scenes = journal_scenes(data, release())
        self.assertEqual(len(scenes), 29)
        self.assertEqual(sum(len(s["records"]) for s in scenes), 48)
        self.assertEqual([row["title"] for row in next(s for s in scenes if s["sceneId"] == "CS-GARAM-SC0033")["records"]], ["확인됨", "요청 내용", "현장 확인 필요"])
        legacy = deepcopy(data)
        del legacy["garamPlayback"]["confirmedRecords"]
        self.assertEqual(journal_scenes(legacy, release()), scenes)
        self.assertNotIn("confirmedRecords", legacy["garamPlayback"])
        self.assertEqual(journal_scenes(dict(data, achievementSeasonId="other"), release()), [])

    def test_confirmation_before_and_after_success(self):
        from app.story_engine import start_story_playback
        scene = "CS-GARAM-SC0033"
        state = start_story_playback(release()[1][scene], scene)
        data = dict(achievementSeasonId="initial", garamPlayback=dict(
            sceneId=scene, checkpoint=state.save_story_checkpoint()))
        advance(data, "continue")
        advance(data, "continue")
        del data["garamPlayback"]["confirmedRecords"]
        self.assertEqual(journal_scenes(data, release()), [])
        before = deepcopy(data)
        with self.assertRaises(ValueError):
            advance(data, "continue")
        self.assertEqual(data, before)
        advance(data, "approved")
        records = journal_scenes(data, release())
        self.assertEqual(len(records[0]["records"]), 3)
        del data["garamPlayback"]["confirmedRecords"]
        self.assertEqual(journal_scenes(data, release()), records)
        advance(data, "continue")
        self.assertEqual(journal_scenes(data, release()), records)

    def test_main_journal_story_opt_in(self):
        from contextlib import nullcontext
        from app.postgres_game_events import api
        player = dict(id="hero", data=dict(version=1, achievementSeasonId="initial",
                      garamPlayback=dict(completedScenes=["CS-GARAM-SC0031"])))
        with patch.object(api, "locked", side_effect=lambda token: nullcontext((None, None, player, 10))):
            old = api.journal("token")
            page = api.journal("token", includeStory=True)
        self.assertEqual(len(page.pop("storyScenes")[0]["records"]), 5)
        self.assertEqual(old, page)

    def test_map_scoped_directions(self):
        from app.postgres_game_story import project_stage

        doc, graphs = release()
        covered = set()
        for scene, graph in graphs.items():
            bindings = doc["scenes"][scene].get("bindings", {})
            stages = bindings.get("stages", {})
            if not stages:
                continue
            for key, command in graph.steps.items():
                if command["op"] not in ("appear","disappear","moveVisual","motion","camera","face"):
                    continue
                for map_id in stages:
                    before = project_stage(graph, Mock(step_id=key, sequence=7), bindings, map_id)
                    after = project_stage(graph, Mock(step_id=command["next"], sequence=8), bindings, map_id)
                    if not before.get("pendingDirection"):
                        self.assertNotEqual(after.get("sourceStepId"), key)
                        continue
                    self.assertNotIn("paths", before)
                    self.assertEqual(after["sourceStepId"], key)
                    self.assertEqual(after["slot"], 8)
                    direction, = after["directions"]
                    self.assertNotIn("next", direction)
                    self.assertEqual(direction["op"], command["op"])
                    actor = command.get("actor")
                    if command["op"] == "moveVisual":
                        route = after["movement"]
                        self.assertEqual(route["origin"], before["anchors"][before["cast"][actor]["anchor"]])
                        self.assertEqual(route["cells"][-1], after["anchors"][after["cast"][actor]["anchor"]])
                    if command["op"] == "appear":
                        self.assertNotIn(actor, before["cast"])
                        self.assertIn(actor, after["cast"])
                    if command["op"] == "disappear":
                        self.assertIn(actor, before["cast"])
                        self.assertNotIn(actor, after["cast"])
                    covered.add((scene, key))
                self.assertIn((scene, key), covered)
            self.assertIsNone(project_stage(graph, Mock(step_id=key), bindings, "unrelated"))
        self.assertEqual(len({scene for scene, _ in covered}), 10)

    def test_fixed_story_battlefield(self):
        from app.rule_errors import RuleError
        from app.postgres_game_battle_view import client_field

        field = dict(name="sample", arenas=["first", "second"], lock=b"lock")
        player = dict(id="hero", channel="sample", data=dict(hp=10, attributes=dict(body=1)))
        encounter = dict(mapId="sample", battlefieldId="second", opponents=[
            dict(ko="감시대", battleActor="pursuer", combatStats=dict(hp=10, attack=1, defense=1))
        ])
        db = Mock()
        state = Mock(current_request_id="request")
        for invalid in (dict(battlefieldId="missing"), dict(battlefieldId=None),
                        dict(mapId="other"), dict(battlefieldId="")):
            with patch("app.postgres_game_story.arena") as load_board, self.assertRaises(RuleError):
                begin_battle(db, player, field, "sample", state, encounter | invalid, 1, {})
            load_board.assert_not_called()
            db.execute.assert_not_called()
            self.assertNotIn("battleId", player["data"])

        terrain = dict(columns=3, rows=2, terrain=["gbg", "ggg"], elevations=["000", "000"],
                       allySpawns=[[0, 0]], enemySpawns=[[2, 0]], name="검수 전장",
                       objects=[dict(id="stone", kind="decoration", position=dict(column=1, row=0),
                                     textureKey="rock", blockedCells=[[1, 0]])])
        documents = {"terrain/battlefields/second.yaml": terrain,
                     "sprite-display-properties.yaml": {"rock": {"displayHeight": 80}}}
        with patch("app.postgres_game_combat.open_verified_map_read_snapshot") as snapshot, \
             patch("app.postgres_game_combat.read_verified_map_source_document",
                   side_effect=lambda path: {"data": documents[path]}):
            snapshot.return_value.__enter__.return_value = (None, field["lock"])
            begin_battle(db, player, field, "sample", state, encounter, 1, {})
        battle = db.execute.call_args.args[1][-1].obj
        board = client_field(battle["battlefield"])
        self.assertEqual((board["id"], board["name"]), ("second", "검수 전장"))
        self.assertEqual((board["sourceMapId"], board["selection"]), ("sample", "fixed"))
        spectator = public_view(battle, "hero", {})["field"]
        self.assertEqual(spectator["cells"], board["cells"])
        self.assertNotIn("apCosts", spectator)
        self.assertEqual(board["objects"][0]["displayHeight"], 80)
        self.assertEqual(board["blocked"], [dict(column=1, row=0)])
        self.assertEqual(board["objects"][0]["position"], board["blocked"][0])

    def test_musketeer_slots_and_combat_stats(self):
        document, graphs = release()
        # 위치는 상대 목록의 0 기준 인덱스이며 수치는 외형 교체 전 값이다.
        expected = {
            ("CS-GARAM-SC0138", "upper", 1): (42, 16, 8, [1, 4]),
            ("CS-GARAM-SC0138", "lower", 1): (42, 16, 8, [1, 4]),
            ("CS-GARAM-SC0179", "farGuard", 0): (85, 18, 9, [2, 4]),
            ("CS-GARAM-SC0271", "watch", 2): (34, 16, 9, [1, 4]),
            ("CS-GARAM-SC0281", "guard", 2): (35, 16, 9, [1, 4]),
            ("CS-GARAM-SC0289", "guard", 2): (35, 16, 9, [1, 4]),
            ("CS-GARAM-SC0292", "guard", 2): (35, 16, 9, [1, 4]),
            ("CS-GARAM-SC0294", "guard", 2): (35, 16, 9, [1, 4]),
            ("CS-GARAM-SC0299", "fight", 2): (35, 16, 9, [1, 4]),
            ("CS-GARAM-SC0328", "guard", 2): (36, 17, 9, [1, 4]),
            ("CS-GARAM-SC0348", "guard", 2): (37, 17, 9, [1, 4]),
            ("CS-GARAM-SC0352", "guard", 2): (37, 17, 9, [1, 4]),
            ("CS-GARAM-SC0396", "front", 2): (39, 18, 10, [1, 4]),
            ("CS-GARAM-SC0396", "last", 2): (39, 18, 10, [1, 4]),
            ("CS-GARAM-SC0397", "guard", 1): (56, 20, 10, [1, 4]),
            ("CS-GARAM-SC0399", "guard", 2): (39, 18, 10, [1, 4]),
        }
        actual = {}
        for scene, graph in graphs.items():
            for step in graph.steps.values():
                if step["op"] != "battle":
                    continue
                encounter = step["encounter"]
                encounters = document["scenes"][scene]["bindings"]["encounters"]
                for index, enemy in enumerate(encounters[encounter].get("opponents", [])):
                    if enemy["battleActor"] == "musketeer":
                        stats = enemy["combatStats"]
                        actual[scene, encounter, index] = (
                            stats["hp"], stats["attack"], stats["defense"], enemy["attackRange"]
                        )
        self.assertEqual(actual, expected)

    def test_all_encounter_appearances(self):
        document, graphs = release()
        scenes, sheets = set(), set()
        # 전용 외형과 함께 등장하는 일반 적의 순서도 유지해야 한다.
        expected_actors = {
            ("CS-GARAM-SC0036", "slope-throwers"): ["pursuer", "pursuer"],
            ("CS-GARAM-SC0404", "last"): ["guard", "guard", "guard"],
            ("CS-GARAM-SC0147", "command"): ["guard", "dren-enemy"],
            ("CS-GARAM-SC0234", "wide"): ["heavy-escort", "barden-enemy"],
            ("CS-GARAM-SC0234", "side"): ["heavy-escort", "barden-enemy"],
            ("CS-GARAM-SC0335", "fight"): ["pursuer", "pursuer"],
            ("CS-GARAM-SC0341", "fight"): ["sabel-enemy"],
            ("CS-GARAM-SC0399", "battle"): ["guard", "orsen-enemy"],
        }
        checked_actors = set()
        # 해당 단계에서 기록실 또는 후방을 지키는 동료는 전투 대열에서 빠진다.
        waiting_member = {
            (246, "side"): "mire",
            (281, "guard"): "raon",
            (282, "guard"): "raon",
            (328, "guard"): "raon",
            (341, "fight"): "raon",
        }
        board = dict(id="sample", columns=5, rows=4, elevations=[[0]*5 for _ in range(4)],
                     blocked=[], allySpawns=[dict(column=0,row=i) for i in range(4)],
                     enemySpawns=[dict(column=4,row=i) for i in range(4)])
        for scene, graph in graphs.items():
            for step_id, step in graph.steps.items():
                if step["op"] != "battle":
                    continue
                scenes.add(scene)
                encounter = document["scenes"][scene]["bindings"]["encounters"][step["encounter"]]
                key = (scene, step["encounter"])
                if key == ("CS-GARAM-SC0335", "fight"):
                    self.assertEqual(step["objective"], "공급 구획의 경비조를 제압한다")
                    self.assertEqual(encounter["label"], step["objective"])
                    self.assertEqual([unit["ko"] for unit in encounter["opponents"]], ["경비조 선봉", "경비조 후위"])
                if key in expected_actors:
                    self.assertEqual([enemy["battleActor"] for enemy in encounter["opponents"]], expected_actors[key])
                    checked_actors.add(key)
                db = Mock()
                player = dict(id="hero", channel="sample", data=dict(hp=10, attributes=dict(body=10)))
                with patch("app.postgres_game_story.arena", return_value=board):
                    field = dict(name=encounter["mapId"], arenas=[encounter.get("battlefieldId", "sample")])
                    state = SimpleNamespace(current_request_id="request", step_id=step_id)
                    begin_battle(db, player, field, scene, state, encounter, 1, {})
                battle = db.execute.call_args.args[1][-1].obj
                number = int(scene[-4:])
                expected = {17: ["raon"], 18: ["raon"], 20: ["raon"],
                            22: ["raon", "mire"], 29: ["raon", "mire"], 30: ["raon", "mire"]}
                if 35 <= number <= 59:
                    expected[number] = ["raon"] if number in (49, 52, 53) else ["raon", "mire"]
                if 70 <= number <= 405:
                    members = ["raon", "mire"]
                    if 118 <= number <= 164 or 244 <= number <= 252:
                        members.append("tessa")
                    elif 284 <= number <= 344:
                        members.append("seon")
                    elif 345 <= number <= 375:
                        members = ["tessa", "mire"]
                    expected[number] = members
                party = [u["storyCompanion"] for u in battle["units"] if u.get("storyCompanion")]
                waiting = waiting_member.get((number, step_id))
                self.assertEqual(party, [key for key in expected.get(number, []) if key != waiting], scene)
                legacy = deepcopy(battle)
                legacy.pop("storyPartyResolved")
                legacy["units"] = [u for u in legacy["units"] if not u.get("storyCompanion")]
                for unit in legacy["units"][1:]:
                    if unit.get("storyOpponent"):
                        kind = "beast" if unit["monsterTypeId"] == "beast" else "human"
                        self.assertEqual((unit["appearance"], unit["sizeClass"]), (kind, "medium"))
                        unit["appearance"] = unit.pop("monsterTypeId")
                        unit.pop("sizeClass")
                for saved in (battle, legacy):
                    before = deepcopy(saved)
                    for state in (public_battle(saved, "hero"), public_view(saved, "hero", {})):
                        self.assertEqual([u["storyCompanion"] for u in state["units"] if u.get("storyCompanion")], party)
                        for index, unit in enumerate(u for u in state["units"] if u["side"] == "enemy"):
                            if not encounter.get("opponents"):
                                self.assertEqual(unit["appearance"], "slime")
                                continue
                            sheet = encounter["opponents"][index]["battleActor"]
                            sheets.add(sheet)
                            self.assertEqual((unit["appearance"], unit["sizeClass"], unit["monsterTypeId"]),
                                             ("beast" if sheet == "beast" else "human", "medium", sheet))
                    self.assertEqual(saved, before)
        self.assertEqual(len(scenes), 156)
        self.assertEqual(checked_actors, set(expected_actors))
        self.assertEqual(sheets, {"guard", "pursuer", "captain", "serk", "beast", "musketeer",
                                  "barden-enemy", "dren-enemy", "heavy-escort", "orsen-enemy", "sabel-enemy"})

    def test_companion_actions_and_old_save(self):
        from app.postgres_game_combat import automatic_turn
        from app.postgres_game_support import settle_support
        from app.postgres_game_tactics import hit_target
        from app.story_companions import restore_party

        positions = [dict(column=i, row=0) for i in range(4)]
        board = dict(columns=4, rows=1, elevations=[[0]*4], blocked=[], allySpawns=positions[:3])
        hero = dict(id="hero", side="ally", position=positions[0], hp=10, maxHp=10, defense=1)
        enemy = dict(id="enemy", side="enemy", position=positions[3], hp=30, defense=1, attack=2, range=[3, 3])
        battle = dict(status="ACTIVE", storySceneId="CS-GARAM-SC0022", battlefield=board,
                      turnId=4, units=[hero, enemy])
        record_action(battle, 0, "ATTACK", 1, damage=1)
        before = deepcopy(battle)
        restore_party(battle)
        self.assertEqual(battle["units"][:2], before.pop("units"))
        for field, value in before.items():
            self.assertEqual(battle[field], value)
        raon, mire = battle["units"][2:]
        automatic_turn(battle, raon, [enemy])
        self.assertEqual(hit_target(battle, hero), (raon, 2))
        automatic_turn(battle, mire, [enemy])
        self.assertLess(enemy["hp"], 30)
        battle.pop("storyPartyResolved")
        raon.pop("storyCombatRole")
        mire["hp"] = 0
        restore_party(battle)
        restore_party(battle)
        self.assertEqual(len(battle["units"]), 4)
        self.assertEqual(mire["hp"], 0)
        automatic_turn(battle, raon, [enemy])
        self.assertTrue(raon["guard"])
        db = Mock()
        settle_support(db, hero, battle, 1)
        db.execute.assert_not_called()
