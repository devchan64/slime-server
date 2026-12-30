import os
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from psycopg import sql

from app import arrival_payment, story_fields
from app.db import connect, migrate
from app.map_asset_source import MAP_ASSET_ROOT_DIRECTORY
from app.postgres_game_field import can_step, loaded_fields
from app.postgres_game_maps import INITIAL_MAPS, safe_start_position
from app.postgres_game_story import act, advance, release, view
from app.rule_errors import RuleError


STORY_STEPS_DB = "story_steps_test"
STORY_STEP_SECONDS = 60


class TravelTests(TestCase):
    def test_saved_tower_position(self):
        from app.postgres_game_entry import recover_tower_position
        tower = dict(column=3, row=4)
        field = dict(spawn=dict(startPoint=tower), cells={(3, 5), (4, 4)})
        data = dict(position=tower.copy(), fp=75)
        recover_tower_position(data, field)
        self.assertEqual(data, dict(position=dict(column=3, row=5), lastPosition=dict(column=3, row=5), fp=75))
        data["position"] = dict(column=4, row=4)
        recover_tower_position(data, field)
        self.assertEqual(data["position"], dict(column=4, row=4))

    def test_blocked_tower_start(self):
        field = dict(spawn=dict(startPoint=dict(column=3, row=4)), cells={(4, 4)})
        self.assertEqual(safe_start_position(field), dict(column=4, row=4))
        field["cells"].clear()
        with self.assertRaises(RuleError):
            safe_start_position(field)

    @skipUnless(MAP_ASSET_ROOT_DIRECTORY.is_dir(), "공개 맵 에셋 필요")
    def test_start_has_walkable_exit(self):
        for name, field in loaded_fields().items():
            with self.subTest(name=name):
                start = safe_start_position(field)
                center = field["spawn"]["startPoint"]
                if field.get("town"):
                    self.assertEqual(start, center)
                else:
                    self.assertNotEqual(start, center)
                x, y = start["column"], start["row"]
                self.assertIn((x, y), field["cells"])
                self.assertTrue(any(can_step(field, start, dict(column=x+dx, row=y+dy))
                                    for dx, dy in ((0,1), (1,0), (0,-1), (-1,0))))


    @skipUnless(MAP_ASSET_ROOT_DIRECTORY.is_dir(), "공개 맵 에셋 필요")
    def test_field_movement_cost_contract(self):
        fields = loaded_fields()
        for name, field in fields.items():
            with self.subTest(name=name):
                view = field["view"]
                costs = view["movementCosts"]
                self.assertEqual(view["safeTown"], field.get("town", False))
                self.assertTrue(all(set(row) == {"tileId", "fp"} for row in costs["rows"]))
                if not view["safeTown"]:
                    self.assertEqual(costs["version"], field["costVersion"])
                    self.assertEqual({row["tileId"]: row["fp"] for row in costs["rows"]}, field["costs"])
                    self.assertIsNone(field["costs"]["water"])
                    self.assertIsNotNone(field["costs"]["road"])

    @skipUnless(MAP_ASSET_ROOT_DIRECTORY.is_dir(), "공개 맵 에셋 필요")
    def test_routes(self):
        maps = loaded_fields()
        visited = {"meadow"}
        for _ in maps:
            visited |= {
                g["target"]
                for name in visited
                for g in maps[name]["connections"]
                if g["target"] in INITIAL_MAPS
            }
        self.assertEqual(visited, INITIAL_MAPS)
        reachable = {}
        for name, field in maps.items():
            if field["connections"]:
                first = field["connections"][0]
            else:
                # 단일 지도 스토리는 출구 대신 실제 시작 장소에서 탐색한다.
                owner = story_fields.owner(name)
                self.assertIsNotNone(owner, name)
                pack = story_fields.packs()[owner]
                self.assertEqual(set(pack[story_fields.FIELDS]), {name})
                first = pack[story_fields.PLACES][0]
                self.assertEqual(first["mapId"], name)
            queue = [(first["column"], first["row"])]
            self.assertIn(queue[0], field["cells"], name)
            cells = set(queue)
            for x, y in queue:
                for a, b in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                    if (a, b) not in cells and can_step(
                        field, {"column": x, "row": y}, {"column": a, "row": b}
                    ):
                        cells.add((a, b))
                        queue.append((a, b))
            for gate in field["connections"]:
                self.assertIn((gate["column"], gate["row"]), cells, (name, gate["id"]))
            reachable[name] = cells
        for pack in story_fields.packs().values():
            for place in pack[story_fields.PLACES]:
                self.assertIn((place["column"], place["row"]), reachable[place["mapId"]], place)
        from app.story_first_hunt import DESTINATIONS, Stop
        for stop, (name, x, y) in DESTINATIONS.items():
            self.assertIn(name, visited)
            self.assertIn((x, y), reachable[name], stop)
        for stop, facility in ((Stop.GUILD, "iseulon-guild"), (Stop.SHOP, "iseulon-bookshop")):
            name, x, y = DESTINATIONS[stop]
            building = next(item for item in maps[name]["facilities"] if item["facilityId"] == facility)
            self.assertEqual(building["entrance"], dict(column=x, row=y))
        for scene, record in release()[0]["scenes"].items():
            bindings = record.get("bindings", {})
            targets = list(bindings.get("positions", {}).values())
            targets.extend(r["position"] for r in bindings.get("regions", {}).values())
            targets.extend(
                dict(e["encounterPosition"], mapId=e["mapId"])
                for e in bindings.get("encounters", {}).values()
            )
            for pos in targets:
                self.assertIn(pos["mapId"], visited)
                self.assertIn((pos["column"], pos["row"]), reachable[pos["mapId"]], (scene, pos))

    @skipUnless(MAP_ASSET_ROOT_DIRECTORY.is_dir(), "공개 맵 에셋 필요")
    def test_city_visuals_match_layouts(self):
        from app.map_asset_source import open_verified_map_read_snapshot, read_verified_map_source_document

        maps = loaded_fields()
        with open_verified_map_read_snapshot():
            layouts = read_verified_map_source_document("city_layouts/index.yaml")["data"]["includes"]["layouts"]
            self.assertEqual(set(layouts), {key for key, field in maps.items() if field.get("town")})
            for key, path in layouts.items():
                with self.subTest(city=key):
                    layout = read_verified_map_source_document("city_layouts/" + path)["data"]
                    field = maps[key]
                    city = field["view"]
                    self.assertEqual(city["terrainRows"], layout["terrainRows"])
                    self.assertEqual(city["terrainMovementVersion"], 2)
                    self.assertEqual(city["elevations"], field["terrain"]["elevations"])
                    self.assertEqual(city["elevations"], layout.get("elevations", [[0] * city["columns"]] * city["rows"]))
                    for group in ("objects", "buildings"):
                        self.assertEqual([v["id"] for v in city[group]], [v["id"] for v in layout[group]])
                    for obj in city["objects"]:
                        self.assertIn("displayHeight", obj)
                    for building in city["buildings"]:
                        self.assertIn("anchorX", building["sprite"])
                        self.assertIn("anchorY", building["sprite"])
                        self.assertNotIn((building["origin"]["column"], building["origin"]["row"]), field["cells"])
                        if building["facilityId"] is not None:
                            self.assertIn(building["facilityKind"], {"guild", "bookshop", "inn", "market", "workshop"})
                            entrance = building["entrance"]
                            self.assertIn((entrance["column"], entrance["row"]), field["cells"])
                        else:
                            self.assertEqual(building["facilityKind"], "residence")

    def test_story_steps(self):
        # 도착 보상 원장과 회수 식량 운송 경로까지 실제 명령에서 확인한다.
        with connect() as admin:
            admin.autocommit = True
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(STORY_STEPS_DB)))
        self.enterContext(patch.dict(os.environ, DB_NAME=STORY_STEPS_DB))
        migrate()
        db = self.enterContext(connect())
        maps = loaded_fields()
        for option in (0, -1):
            data = dict(achievementSeasonId="initial", achievements={}, seasonalAchievements={}, coins=0,
                        cp=0, cpGeneral=0, cpSeasonal=0, sp=0, cpLedger=[], spLedger=[],
                        skills=dict(physical_activity=1, literacy=1),
                        attributes=dict(body=6, intellect=1, spirit=1), hp=30, fp=200, fpUpdatedAt=0,
                        fpLoginDate=None)
            player = dict(id=str(uuid4()), data=data)
            seen = set()
            for index in range(11000):
                step = view(data)
                seen.add(step["sceneId"])
                if step["status"] == "COMPLETED":
                    break
                pos = (step["region"] or {}).get("position", {"mapId": "meadow", "column": 1, "row": 1})
                data["position"] = {"column": pos["column"], "row": pos["row"]}
                data["lastMapId"] = pos["mapId"]
                step = view(data)
                if step.get("eventMaze") and "stage" not in step["eventMaze"]:
                    self.walk_depot(data, step)
                    step = view(data)
                if step.get("eventMaze", {}).get("stage"):
                    maze = step["eventMaze"]
                    self.assertNotIn("fieldStage", step)
                    self.assertEqual((maze["x"], maze["y"], maze["moves"]), (5, 1, {}))
                    stage = maze["stage"]
                    self.assertEqual(view(data)["eventMaze"]["stage"], stage)
                    if step["op"] == "say":
                        self.assertIsNone(stage["current"])
                    else:
                        self.assertEqual(stage["current"]["op"], step["op"])
                        self.assertNotIn("next", stage["current"])
                    if step["stepId"] == "step-06":
                        self.assertEqual([cue["actor"] for cue in stage["history"] if cue["op"] == "appear"],
                                         ["세르크", "도윤"])
                if step.get("action") == "TAKE_COMPASS":
                    names = {"ko": "이슬 초원", "en": "Dew Meadow"}
                    fields = {"meadow": {"worldV2": {"nameTranslations": names}}}
                    region = view(data, fields)["region"]
                    self.assertEqual(region["position"], {"mapId": "meadow", "column": 23, "row": 15})
                    self.assertEqual(region["mapNameTranslations"], names)
                action = step.get("action")
                if step["op"] == "choice":
                    action = step["options"][option]["id"]
                if step["op"] == "inspect" and not action:
                    action = next(t["id"] for t in step["targets"] if t["id"] not in step["findings"])
                if action == "BATTLE":
                    advance(data, "battle", "victory")
                    continue
                act(
                    db, player, {"name": pos["mapId"]},
                    SimpleNamespace(action=action, stepRequestId=step["requestId"], requestId=step["requestId"]),
                    index * STORY_STEP_SECONDS, maps,
                )
            self.assertEqual(step["status"], "COMPLETED")
            self.assertEqual(seen, set(release()[1]))
            # 빈 예산의 첫 도착 보상은 두 경로 모두 각자의 미지급 건으로 남는다.
            payment = db.execute(arrival_payment.ROW, (player["id"], *arrival_payment.KEY)).fetchone()
            self.assertIsNotNone(payment)
            self.assertEqual(payment["status"], "PENDING")
            cart = data["garamPlayback"]["recoveredGrainCart"]
            self.assertLessEqual(cart["arrivedAt"], cart["distributedAt"])


    def walk_depot(self, data, step):
        paths = {
            (9, "step-03"): "ENNEESSEENN", (9, "step-09"): "EE", (9, "step-10"): "EE",
            (10, "step-01"): "WWSS", (10, "step-04"): "NNWWSSWWNNTSSEENNEESS",
            (11, "step-01"): "EE", (11, "step-05"): "WW",
            (12, "step-01"): "NNWW", (12, "step-04"): "EESS", (12, "step-07"): "EEEEE",
        }
        def submit(action):
            act(None, {"data": data}, {"name": "meadow"},
                SimpleNamespace(action=action, stepRequestId=step["requestId"]), 0)

        with self.assertRaises(RuleError):
            submit(step["action"])
        for direction in paths[int(step["sceneId"][-2:]), step["stepId"]]:
            maze = view(data)["eventMaze"]
            action = maze["pickupAction"] if direction == "T" else maze["moves"][direction]
            submit(action)
            with self.assertRaises(RuleError):
                submit(action)
        if step["sceneId"] == "CS-GARAM-SC0009" and step["stepId"] == "step-03":
            maze = view(data)["eventMaze"]
            self.assertEqual(maze["moves"], {})
            self.assertIsNone(maze["stage"]["current"])
        else:
            self.assertNotIn("eventMaze", view(data))


class GateProjectionTests(TestCase):
    @skipUnless(MAP_ASSET_ROOT_DIRECTORY.is_dir(), "공개 맵 에셋 필요")
    def test_guard_centers_match_city_gates(self):
        maps = loaded_fields()
        self.assertTrue(maps["meadow"]["view"]["guardCenters"])
        for key, field in maps.items():
            view = field["view"]
            gates = {gate["id"]: gate for gate in view["connections"]}
            for gate in gates.values():
                destination = maps[gate["target"]]["worldV2"]
                self.assertEqual(gate["targetSafeTown"], destination["safeTown"])
                self.assertEqual(gate["targetNameTranslations"]["ko"], gate["targetName"])
            for guard in view["guardCenters"]:
                gate = gates[guard["connectionId"]]
                self.assertEqual(guard["mapId"], key)
                self.assertTrue(guard["name"].strip())
                self.assertTrue(gate["targetSafeTown"])
                self.assertEqual(guard["cityId"], gate["target"])
                self.assertEqual(guard["position"], {k: gate[k] for k in ("column", "row")})


class CityDocumentTests(TestCase):
    def test_owned_documents_at_validity_boundaries(self):
        from app.postgres_game_documents import citizenship_summary, permit_summary

        fields = {"town": {"worldV2": {"nameTranslations": {"ko": "시험 도시"}}}}
        citizen = dict(cityId="town", playerId="visitor", startsAt=10, expiresAt=604810, source="initial")
        permit = dict(cityId="town", playerId="visitor", issuedAt=10, expiresAt=604810,
                      instanceId="pass", issuerId="gate", itemId="city-traveler-permit")
        player = dict(id="visitor", data=dict(
            citizenships=[citizen, dict(citizen, playerId="other")],
            travelerPermits=[permit, permit, dict(permit, playerId="other", instanceId="other-pass")],
        ))
        for now, status in [(9, "PENDING"), (10, "VALID"), (604810, "EXPIRED")]:
            with self.subTest(now=now):
                for project in (citizenship_summary, permit_summary):
                    record, = project(player, fields, now)["records"]
                    self.assertEqual(record["cityName"], "시험 도시")
                    self.assertEqual(record["status"], status)

    def test_permit_issuer_matches_both_city_and_guard(self):
        from app.postgres_game_documents import permit_summary

        guard = dict(id="gate", cityId="town", name="동문 경비센터")
        fields = {"outside": {"view": {"guardCenters": [guard]}}}
        permit = dict(cityId="town", playerId="visitor", issuedAt=10, expiresAt=604810,
                      instanceId="pass", issuerId="gate", itemId="city-traveler-permit")
        player = dict(id="visitor", data=dict(travelerPermits=[permit]))
        record, = permit_summary(player, fields, 20)["records"]
        self.assertEqual(record["issuerName"], "동문 경비센터")
        self.assertNotIn("issuerName", permit)
        for change in (dict(cityId="other"), dict(id="old")):
            fields["outside"]["view"]["guardCenters"] = [dict(guard, **change)]
            record, = permit_summary(player, fields, 20)["records"]
            self.assertNotIn("issuerName", record)
            self.assertEqual(record["issuerId"], "gate")
