from concurrent.futures import ThreadPoolExecutor
import os
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from app import channel_jobs
from app.db import connect, migrate
from app.game_roles import grant_game_roles
from app.postgres_accounts import create_account
from app.postgres_game import channel_id, load_world
from app.postgres_game_api import create_game_api
from app.postgres_worker import advance_channel, tick

EQUIPMENT_INDEX_PATH = "ledger/items/equipment/index.yaml"
LOCKED_WORLDS_DB = "locked_worlds_test"


def api_connection():
    db = connect()
    db.execute("SET LOCAL ROLE sample_api")
    return db


def worker_connection():
    db = connect()
    db.autocommit = True
    db.execute("SET ROLE sample_worker")
    return db


class GameTests(TestCase):
    def assert_equivalent_response(self, left, right):
        def normalized(response):
            state = response["state"].copy()
            self.assertGreater(state.pop("serverTime"), 0)
            return dict(response, state=state)
        self.assertEqual(normalized(left), normalized(right))

    @classmethod
    def setUpClass(cls):
        with connect() as admin:
            admin.autocommit = True
            admin.execute("CREATE DATABASE world_test")
        env = patch.dict(os.environ, DB_NAME="world_test")
        env.start()
        cls.addClassCleanup(env.stop)
        migrate()
        with connect() as db:
            db.execute("CREATE ROLE sample_api; CREATE ROLE sample_worker")
            grant_game_roles(db, "sample_api", "sample_worker")
        cls.channel = channel_id(load_world())

    def setUp(self):
        self.credentials = {"login_name": uuid4().hex, "password": uuid4().hex}
        with connect() as db:
            self.player = create_account(db, **self.credentials)
        # HTTP 경계와 서비스가 여는 모든 연결에 운영 API와 동일한 제한 역할을 적용한다.
        for module in (
            "application.chat_access",
            "application.direct_messages",
            "application.encounters",
            "application.field_move",
            "application.item_operations",
            "application.parcels",
            "application.reward_claims",
            "application.spectating",
            "application.stream",
            "application.travel",
            "application.world_entry",
            "game_extensions",
            "player_save_slots",
            "postgres_auth_api",
            "postgres_game_api",
            "postgres_game_chat",
            "postgres_game_costumes",
            "postgres_game_entry",
            "postgres_game_events.api",
            "postgres_game_guild",
            "postgres_game_items",
            "postgres_game_parcels",
            "postgres_game_party",
            "postgres_game_players",
            "postgres_game_rewards",
            "postgres_game_stream",
            "postgres_game_travel",
):
            override = patch("app." + module + ".connect", api_connection)
            override.start()
            self.addCleanup(override.stop)
        self.client = TestClient(create_game_api())
        self.client.app.state.fields = self.client.app.state.fields.copy()
        self.addCleanup(self.client.close)
        self.login()

    def test_account_music_volume(self):
        path = "/v1/account/music-volume"
        self.assertEqual(self.client.get(path).json(), {"volume": 30})
        self.assertEqual(self.client.post(path, json={"volume": 0}).json(), {"volume": 0})
        for invalid in (-1, 101, True, 1.5, "30"):
            self.assertEqual(self.client.post(path, json={"volume": invalid}).status_code, 422)
        original = self.credentials
        self.credentials = {"login_name": uuid4().hex, "password": uuid4().hex}
        with connect() as db:
            create_account(db, **self.credentials)
        self.login()
        self.assertEqual(self.client.get(path).json(), {"volume": 30})
        spoof = {"volume": 99, "player_id": self.player}
        self.assertEqual(self.client.post(path, json=spoof).status_code, 422)
        self.assertEqual(self.client.post(path, json={"volume": 100}).json(), {"volume": 100})
        self.credentials = original
        self.login()
        self.assertEqual(self.client.get(path).json(), {"volume": 0})

    def login(self):
        response = self.client.post("/v1/auth/community/login", json=self.credentials)
        self.client.headers["Authorization"] = "Bearer " + response.json()["access_token"]

    def world(self):
        response = self.client.get("/v1/community/world")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def post(self, operation, revision, **args):
        return self.client.post("/v1/community/" + operation, json=dict(revision=revision, **args))

    def chat_hello(self):
        response = self.client.post("/v1/chat/tickets")
        self.assertEqual(response.status_code, 200, response.text)
        return dict(protocolVersion=2, ticket=response.json()["ticket"])

    def test_chat(self):
        from starlette.websockets import WebSocketDisconnect
        from app.postgres_worker import prune_chat

        self.assertEqual(self.client.post("/v1/chat/tickets").status_code, 409)
        initial = self.world()
        url = "/v1/game/messages"
        body = dict(requestId=str(uuid4()), expectedVersion=0, text="안녕하세요")
        self.assertEqual(self.client.post(url, json=dict(body, text=" ")).status_code, 422)
        self.assertEqual(self.client.post(url, json=dict(body, expectedVersion=4)).status_code, 409)
        sent = self.client.post(url, json=body)
        self.assertEqual(sent.status_code, 200, sent.text)
        self.assertEqual(self.client.post(url, json=body).json(), sent.json())
        self.assertEqual(self.client.post(url, json=dict(body, text="변경")).status_code, 409)
        self.assertEqual(self.client.post(url, json=dict(body, requestId=str(uuid4()))).status_code, 429)
        self.assertEqual(self.world(), initial)
        hello = self.chat_hello()
        with self.client.websocket_connect("/v1/chat/realtime") as ws:
            ws.send_json(hello)
            frame = ws.receive_json()
            self.assertEqual(frame["room"], "map:" + self.channel)
            self.assertEqual(frame["messages"][-1]["id"], sent.json()["messageId"])
            self.login()
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()
        for invalid in (hello, self.chat_hello()):
            with connect() as db:
                db.execute("UPDATE game.chat_tickets SET expires=0 WHERE player=%s", (self.player,))
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect("/v1/chat/realtime") as ws:
                    ws.send_json(invalid)
                    ws.receive_json()
        with connect() as db:
            db.execute("""UPDATE game.channels SET data=jsonb_set(data,'{messages,0,at}','0') WHERE id=%s""",
                       (self.channel,))
        with worker_connection() as db:
            prune_chat(db)
            self.assertEqual(db.execute("SELECT data->'messages' AS m FROM game.channels WHERE id=%s",
                                        (self.channel,)).fetchone()["m"], [])

    def test_readiness(self):
        from app.worker_release_status import record_worker_release_status
        with worker_connection() as db:
            self.assertEqual(self.client.get("/readyz").status_code, 503)
            record_worker_release_status(db)
            self.assertEqual(self.client.get("/readyz").json(), {"ok": True})
            db.execute("""INSERT INTO game.worker_release_status VALUES
                          ('community:old',repeat('0',64),1,extract(epoch from clock_timestamp()))""")
            self.assertEqual(self.client.get("/readyz").status_code, 503)
            db.execute("UPDATE game.worker_release_status SET seen=0 WHERE worker_id='community:old'")
            self.assertEqual(self.client.get("/readyz").status_code, 200)
            db.execute("UPDATE game.worker_release_status SET seen=0")
            self.assertEqual(self.client.get("/readyz").status_code, 503)

    def test_no_sponsor(self):
        url = "/v1/sponsorship/status"
        response = self.client.get(url)
        self.assertEqual(response.json(), {"enabled": False})
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.client.headers.pop("Authorization")
        self.assertEqual(self.client.get(url).status_code, 401)

    def test_world_battle(self):
        self.assertEqual(self.world()["playerId"], self.player)
        self.assertEqual(self.post("attack", 0).status_code, 409)
        self.assertEqual(self.post("move", 0, column=3, row=0).status_code, 409)
        self.assertEqual(self.post("move", 0, column=1, row=0).status_code, 200)
        self.assertEqual(self.post("attack", 0).status_code, 409)
        for revision, hp in enumerate((7, 3, 0), 1):
            self.assertEqual(self.post("attack", revision).json()["encounter"]["remaining"], hp)
        self.assertEqual(self.post("attack", 4).status_code, 409)
        self.login()
        self.assertEqual(self.world()["encounter"]["remaining"], 0)

    def test_retry_and_parallel_workers(self):
        self.world()
        request = str(uuid4())
        submit = lambda: self.post("explorations", 0, requestId=request).json()
        self.assertFalse(submit()["settled"])
        self.assertFalse(submit()["settled"])
        self.assertEqual(self.world()["pendingExploration"], request)
        self.assertEqual(self.post("move", 0, column=1, row=0).status_code, 409)
        self.assertEqual(self.post("explorations", 1, requestId=request).status_code, 409)

        def step(_):
            with worker_connection() as db:
                return tick(db, self.channel)

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(step, range(2))), 1)
        self.assertTrue(submit()["settled"])
        self.login()
        self.assertEqual(self.world()["coins"], 17)
        self.assertIsNone(self.world()["pendingExploration"])

    def test_claimed_worker_waits_for_short_channel_lock(self):
        import time
        self.world()
        self.post("explorations", 0, requestId=str(uuid4()))
        with worker_connection() as db, ThreadPoolExecutor(1) as pool:
            job = channel_jobs.claim(self.channel, worker_database_session=db)
            with connect() as blocker:
                blocker.execute("SELECT id FROM game.channels WHERE id=%s FOR UPDATE", (self.channel,))
                pending = pool.submit(advance_channel, db, self.channel, job)
                time.sleep(0.05)
                self.assertFalse(pending.done())
            self.assertTrue(pending.result(timeout=3))
        self.assertEqual(self.world()["coins"], 17)

    def test_claimed_worker_releases_busy_channel(self):
        self.world()
        self.post("explorations", 0, requestId=str(uuid4()))
        with worker_connection() as db:
            job = channel_jobs.claim(self.channel, worker_database_session=db)
            with connect() as blocker:
                blocker.execute("SELECT id FROM game.channels WHERE id=%s FOR UPDATE", (self.channel,))
                self.assertFalse(advance_channel(db, self.channel, job))
            self.assertTrue(tick(db, self.channel))
        self.assertEqual(self.world()["coins"], 17)

    def test_lease_takeover_and_rollback(self):
        self.world()
        self.post("explorations", 0, requestId=str(uuid4()))
        with worker_connection() as db:
            old = channel_jobs.claim(self.channel, worker_database_session=db)
            db.execute("UPDATE game.channel_jobs SET lease_expires_at=0")
            new = channel_jobs.claim(self.channel, worker_database_session=db)
            with self.assertRaises(channel_jobs.LeaseLost):
                advance_channel(db, self.channel, old)
            with patch.object(channel_jobs, "complete", side_effect=RuntimeError), self.assertRaises(RuntimeError):
                advance_channel(db, self.channel, new)
            self.assertEqual(self.world()["coins"], 0)
            self.assertTrue(advance_channel(db, self.channel, new))
            self.assertEqual(self.world()["coins"], 17)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                db.execute("SELECT * FROM game_auth.accounts")

    def test_existing_data_and_unauthorized(self):
        with connect() as db:
            db.execute("""INSERT INTO game.players(id,data) VALUES (%s,'{"version":9,"coins":88}')""", (self.player,))
        self.assertEqual(self.client.get("/v1/community/world").status_code, 409)
        self.client.headers.pop("Authorization")
        self.assertEqual(self.client.get("/v1/community/world").status_code, 401)
        with connect() as db:
            self.assertEqual(db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"],
                             {"version": 9, "coins": 88})

    def legacy_player(self):
        from psycopg.types.json import Jsonb
        other = uuid4().hex
        with connect() as db:
            for player, season in [(self.player, "first"), (other, "second")]:
                db.execute("INSERT INTO game.players(id,data) VALUES (%s,%s)", (
                    player, Jsonb(dict(name=season, achievementSeasonId=season, coins=21, internal="hidden"))))
            db.execute("INSERT INTO game.story_characters(owner_id,season_id,player_id) VALUES (%s,'second',%s)",
                       (self.player, other))
        return other

    def test_existing_binding(self):
        owner = uuid4().hex
        identity = ("https://issuer.example", uuid4(), owner)
        with connect() as db:
            db.execute("INSERT INTO game.cognito_players(issuer,subject,player_id) VALUES (%s,%s,%s)", identity)
            with self.assertRaises(ValueError):
                create_account(db, owner, owner, existing=(*identity[:2], self.player))
            self.assertEqual(create_account(db, owner, owner, existing=identity), owner)
            with self.assertRaises(psycopg.errors.UniqueViolation):
                create_account(db, uuid4().hex, owner, existing=identity)
        self.credentials = dict(login_name=owner, password=owner)
        self.login()
        self.assertEqual(self.client.get("/v1/auth/me").json()["user_id"], owner)

    def enable_world_staff(self):
        from app.application import world_equipment

        # 등록 검수본에서는 실제 지급 정의를 사용한다. 미등록 공개 샘플만 시험 정의로 보완한다.
        if world_equipment.definition() is not None:
            return
        staff = dict(name="연습용 스태프", englishName="Training staff", description="훈련용",
                     slot="main_hand", category="staff", version=1, weightG=500, maxDurability=20,
                     referencePriceP=0, statBonus=dict(attackFlat=0, defenseFlat=0))
        import yaml
        from app import item_catalog

        # 배포 입력 사본만 바꾼 뒤 공유 캐시에 남기지 않고 실제 로더를 거친다.
        files = dict(item_catalog.collect())
        index = yaml.safe_load(files[EQUIPMENT_INDEX_PATH])
        index["data"]["worldStarterEquipment"] = {"training-staff": staff}
        files[EQUIPMENT_INDEX_PATH] = yaml.safe_dump(index).encode()
        with patch.object(item_catalog, "collect", return_value=files):
            rules = item_catalog.catalog.__wrapped__()
        self.assertNotIn("training-staff", rules["craft"])
        self.enterContext(patch("app.application.world_equipment.catalog", return_value=rules))

    def check_world_starting_attack(self, pid):
        """첫 입장 전 장착 검사는 롤백해 실제 시작 가방과 버전을 보존한다."""
        from types import SimpleNamespace
        from app.combat_stats import player_stats
        from app.domain.action_points import basic_attack_cost, battle_action_costs
        from app.postgres_game_inventory import catalog, equip
        from app.postgres_game_tactics import capture_tactics

        cost = basic_attack_cost(battle_action_costs(catalog()))
        with api_connection() as db, db.transaction(force_rollback=True):
            player = db.execute("SELECT * FROM game.players WHERE id=%s FOR UPDATE", (pid,)).fetchone()
            data = player["data"]
            staff, = db.execute("""SELECT id,state_version FROM game.equipment_instances
                WHERE owner_player_id=%s AND retired_at IS NULL""", (pid,)).fetchall()
            for equipped in (False, True):
                if equipped:
                    command = SimpleNamespace(slot="main_hand", instanceId=staff["id"],
                                              expectedInstanceVersion=staff["state_version"], requestId=uuid4())
                    equip(db, player, command, channel_jobs.database_time(db))
                actor = dict(equipment=data.get("equipmentLoadout") or dict(slots={}))
                capture_tactics(actor, data)
                weapon = actor["equipment"]["slots"].get("main_hand")
                if equipped:
                    self.assertEqual(weapon["instanceId"], staff["id"])
                else:
                    self.assertIsNone(weapon)
                self.assertGreater(player_stats(data)[0], 0)
                self.assertTrue(actor.get("basicAttackAvailable", True))
                self.assertGreaterEqual(actor["ap"], cost)
                self.assertEqual(data["skills"], dict(physical_activity=1, speaking=0))

    def check_unplayed_world_choices(self, fields, roster, selection):
        """가람 첫 장면 전에도 모든 전용 캐릭터를 생성하고 삭제 후 원래 저장본으로 복귀한다."""
        def story_data():
            with connect() as db:
                return db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]

        original = story_data()
        for season in ("initial", "trace", "saenyeok", "feinn"):
            with self.subTest(season=season):
                choices = self.client.get(roster).json()
                self.assertEqual(len(choices["characters"]), 1)
                request = dict(selection, seasonId=season, generation=choices["generation"])
                if season == "initial":
                    chosen = self.concurrent_world_creation(roster, request)
                else:
                    chosen = self.client.post(roster, json=request)
                self.assertEqual(chosen.status_code, 200, chosen.text[:300])
                target = chosen.json()["user_id"]
                self.assertEqual(self.client.post(roster, json=request).status_code, 409)
                with connect() as db:
                    data = db.execute("SELECT data FROM game.players WHERE id=%s", (target,)).fetchone()["data"]
                    gear = db.execute("""SELECT definition_id,equipped_slot FROM game.equipment_instances
                        WHERE owner_player_id=%s AND retired_at IS NULL""", (target,)).fetchall()
                self.assertEqual(gear, [dict(definition_id="training-staff", equipped_slot=None)])
                self.assertEqual(data["worldSourceStory"], season)
                self.assertEqual((data["cp"], data["sp"], data["cpGeneral"], data["cpSeasonal"]), (3, 3, 3, 0))
                self.assertEqual(data["skills"], dict(physical_activity=1, speaking=0))
                self.assertEqual(data["citizenships"][0]["cityId"], "iseulon")
                self.check_world_starting_attack(target)
                with patch("app.application.world_entry.database_time", return_value=original["fpUpdatedAt"]):
                    self.check_world_city_return(fields, target, data["version"])
                deleted = self.client.post(roster + "/open-world/delete", json=dict(
                    fromPlayerId=target, characterId=target, generation=self.client.get(roster).json()["generation"],
                    confirmation=request["nickname"]))
                self.assertEqual(deleted.status_code, 200, deleted.text[:300])
                self.assertEqual(deleted.json()["user_id"], self.player)
                self.assertEqual(story_data(), original)

    def concurrent_world_creation(self, roster, request):
        """기기 교체 중 생성 응답을 놓쳐도 명단 재조회로 한 명만 확인하고 이전 요청을 거절한다."""
        orders = [request.copy(), request.copy()]
        responses = self.confirm_from_replacement_session(roster, orders, refresh_generation=True)
        self.assertCountEqual([response.status_code for response in responses], [200, 409])
        chosen = next(response for response in responses if response.status_code == 200)
        rejected = next(response for response in responses if response.status_code == 409)
        self.assertEqual(rejected.json()["code"], "SESSION_EXPIRED")
        replay = self.client.post(roster, json=orders[0])
        self.assertEqual(replay.status_code, 409)
        self.assertEqual(replay.json()["code"], "SESSION_EXPIRED")
        current = self.client.get(roster).json()
        self.assertEqual(current["generation"], orders[0]["generation"] + 1)
        self.assertEqual(len(current["characters"]), 2)
        with connect() as db:
            slots = db.execute("""SELECT s.player_id FROM game.story_characters s
                JOIN game.cognito_players a ON a.player_id=s.owner_id
                WHERE s.owner_id=%s AND s.season_id='@world' AND s.selected
                  AND s.player_id=a.open_world_player_id""", (self.player,)).fetchall()
        self.assertEqual(slots, [dict(player_id=chosen.json()["user_id"])])
        return chosen

    def open_world_fixture(self, world):
        """실제 지도에서 시험 월드와 기본 캐릭터를 준비한다. 개방 설정은 검사 종료 시 해제한다."""
        from app.application import costumes
        from app.map_asset_source import MAP_ASSET_ROOT_DIRECTORY
        from app.postgres_game_world import initialize, load_worlds

        if not MAP_ASSET_ROOT_DIRECTORY.is_dir():
            self.skipTest("공개 맵 에셋이 설치되지 않았습니다.")
        fields = {}
        worlds = load_worlds(fields)
        self.client.app.state.fields = fields
        self.enterContext(patch("app.runtime_fields.runtime_fields", return_value=fields))
        series, outfits = costumes.policy()
        from datetime import datetime, timedelta
        from app.domain import world_season

        today = datetime.now(world_season.SEOUL)
        monday = (today - timedelta(days=today.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        series = dict(series, serviceStatus="OPEN", worldId=world, worldSeasonId="first",
                      worldSeasonStartsAt=int(monday.timestamp()), worldSeasonPolicyVersion=1)
        for module in ("app.costume_policy", "app.application.costumes"):
            self.enterContext(patch(module + ".policy", return_value=(series, outfits)))
        with connect() as db:
            initialize(db, worlds)
        created = self.client.post("/v2/players/me", json=dict(requestId=str(uuid4()), expectedVersion=0,
                                                               nickname="traveler"))
        self.assertEqual(created.status_code, 200, created.text[:300])
        roster = "/v2/players/me/story-characters"
        selection = dict(fromPlayerId=self.player, generation=self.client.get(roster).json()["generation"],
                         seasonId="initial", mode="WORLD_STORY", nickname="wanderer")
        return fields, worlds, series, monday, roster, selection

    def test_story_return_from_outside_region(self):
        """다른 편의 채널에서 복귀할 때 정원 실패와 재전송이 저장 위치를 중복 변경하지 않는다."""
        from app.application import world_entry
        from app.rule_errors import RuleError
        from psycopg.types.json import Jsonb

        self.open_world_fixture("return")
        path = "/v1/world/enter"
        profile = world_entry.initial()

        def saved():
            with connect() as db:
                return db.execute("SELECT channel,epoch,data FROM game.players WHERE id=%s",
                                  (self.player,)).fetchone()

        for mode in ("LOBBY", "FIELD"):
            with self.subTest(mode=mode):
                misplaced = dict(mode=mode, position=dict(column=1, row=1), lastMapId="waterknot",
                                 lastPosition=dict(column=1, row=1))
                with connect() as db:
                    db.execute("UPDATE game.players SET channel='waterknot',data=data||%s WHERE id=%s",
                               (Jsonb(misplaced), self.player))
                before = saved()
                body = dict(requestId=str(uuid4()), expectedVersion=before["data"]["version"])
                with patch.object(world_entry, "check_seat", side_effect=RuleError("CHANNEL_FULL", "만석")):
                    blocked = self.client.post(path, json=body)
                    self.assertEqual(blocked.json()["code"], "CHANNEL_FULL", blocked.text[:300])
                self.assertEqual(saved(), before)
                result = self.client.post(path, json=body)
                self.assertEqual(result.status_code, 200, result.text[:300])
                after = saved()
                self.assertEqual(after["channel"], profile["startMapId"])
                self.assertEqual(after["epoch"], before["epoch"] + 1)
                self.assertEqual(after["data"]["lastMapId"], profile["startMapId"])
                for key in ("position", "lastPosition"):
                    self.assertEqual(after["data"][key], profile["startPosition"])
                self.assertEqual(self.client.post(path, json=body).json(), result.json())
                self.assertEqual(saved(), after)

    def test_zz_world_midnight_points(self):
        """스토리 첫 충전과 월드 첫 입장 사이에 자정을 넘겨도 3분 회복의 기준은 유지한다."""
        from datetime import datetime
        from app.application import account_field_points
        from app.domain.world_season import SEOUL
        from psycopg.types.json import Jsonb

        start = int(datetime.now(SEOUL).replace(hour=23, minute=59, second=30, microsecond=0).timestamp())
        now = start
        for module in ("world_entry", "characters"):
            self.enterContext(patch("app.application." + module + ".database_time", side_effect=lambda db: now))
        self.enterContext(patch("app.postgres_game_players.database_time", side_effect=lambda db: now))
        self.enterContext(patch("app.channel_jobs.database_time", side_effect=lambda db: now))
        _, _, _, _, roster, selection = self.open_world_fixture("midnight")
        self.enable_world_staff()

        def stored_points(pid):
            with connect() as db:
                row = db.execute("SELECT data FROM game.players WHERE id=%s", (pid,)).fetchone()
                return account_field_points.values(row["data"])

        def state():
            response = self.client.get("/v1/game/state")
            self.assertEqual(response.status_code, 200, response.text[:250])
            return response.json()["me"]

        self.assertEqual(state()["fp"], 400)
        with connect() as db:
            fraction = dict(fpFractionHundredths=75, fpPrecisionPolicyVersion=2)
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s", (Jsonb(fraction), self.player))
        original = stored_points(self.player)
        self.assertEqual(original["fpUpdatedAt"], start)
        chosen = self.client.post(roster, json=selection)
        self.assertEqual(chosen.status_code, 200, chosen.text[:200])
        target = chosen.json()["user_id"]
        self.assertEqual(stored_points(self.player), original)
        now = start + 30
        enter = dict(requestId=str(uuid4()), expectedVersion=state()["version"])
        entered = self.client.post("/v1/world/enter", json=enter)
        self.assertEqual(entered.status_code, 200, entered.text[:200])
        from app.postgres_game_inventory import catalog
        policy = catalog()["firstAid"]
        public = {key: policy[key] for key in (
            "version", "minimumUseLevel", "literacyRequired", "restorationHp", "consumableId", "consumedOnSuccess"
        )}
        self.assertEqual(entered.json()["state"]["me"]["firstAid"], public)
        self.assertEqual(state()["firstAid"], public)
        self.assertEqual(entered.json()["state"]["me"]["fp"], 800)
        owner = dict(original, fp=800, fpLoginDate=datetime.fromtimestamp(now, SEOUL).date().isoformat())
        for elapsed, balance, next_charge in ((179,800,180),(180,801,360),(539,802,540)):
            now = start + elapsed
            me = state()
            self.assertEqual((me["fp"], me["fpNextChargeAt"]), (balance, start+next_charge))
            self.assertEqual(self.client.post("/v1/world/enter", json=enter).json(), entered.json())
            self.assertEqual(stored_points(self.player), owner)
            self.assertEqual(stored_points(target), {})

        delete = dict(fromPlayerId=target, characterId=target, generation=selection["generation"],
                      confirmation=selection["nickname"])
        self.assertEqual(self.client.post(roster+"/open-world/delete", json=delete).status_code, 409)
        self.assertEqual(stored_points(self.player), owner)
        delete["generation"] = chosen.json()["generation"]
        deleted = self.client.post(roster+"/open-world/delete", json=delete)
        self.assertEqual(deleted.status_code, 200, deleted.text[:200])
        self.assertEqual(stored_points(self.player), owner)
        replacement = dict(selection, generation=deleted.json()["generation"], seasonId="trace")
        created = self.client.post(roster, json=replacement)
        self.assertEqual(created.status_code, 200, created.text[:200])
        now = start + 540
        command = dict(requestId=str(uuid4()), expectedVersion=state()["version"])
        resumed = self.client.post("/v1/world/enter", json=command)
        self.assertEqual(resumed.status_code, 200, resumed.text[:200])
        self.assertEqual(resumed.json()["state"]["me"]["fp"], 803)
        self.assertEqual(stored_points(self.player), dict(owner, fp=803, fpUpdatedAt=now))
        self.assertEqual(stored_points(created.json()["user_id"]), {})

    def test_zz_world_shop_recreation(self):
        from app.application import wardrobe
        from app.domain.world_season import DURATION
        from app.repositories.world_seasons import register

        _, _, series, monday, roster, selection = self.open_world_fixture("replacement")
        self.enable_world_staff()
        start = int(monday.timestamp())
        with connect() as db:
            register(db, dict(series, worldSeasonId="second", worldSeasonStartsAt=start+DURATION))
            db.execute("""INSERT INTO game.world_season_awards
                (world_id,season_id,owner_id,points,statement,awarded_at)
                VALUES ('replacement','first',%s,100,'{"total":100}',%s)""", (self.player, start+DURATION))
        from app import costume_policy
        from app.postgres_game_world import initialize
        rules = costume_policy.policy()[1]
        default = rules["costumes"][rules["defaultCostumeId"]]
        sale = dict(rules, costumes=dict(rules["costumes"], trial=default))
        now = start + DURATION
        with (patch.dict(series, worldSeasonId="second", worldSeasonStartsAt=now,
                         seasonShopCostumes={"second":["trial"]}),
              patch.object(costume_policy, "policy", return_value=(series, sale)),
              patch.object(wardrobe, "policy", return_value=(series, sale)),
              patch("app.postgres_game_players.database_time", return_value=now),
              patch("app.application.characters.database_time", return_value=now),
              patch("app.application.season_shop.database_time", return_value=now)):
            with connect() as db:
                initialize(db, dict(iseulon=dict(mapDefinitionId="iseulon", version=0, status="OPEN", monsters=[])))
            first = self.client.post(roster, json=selection)
            self.assertEqual(first.status_code, 200, first.text[:300])
            target = first.json()["user_id"]
            path = "/v1/world/season-shop"
            for index in (0, 0, 1):
                quote = self.client.get(path).json()
                offer = quote.pop("offers")[index]
                order = dict(quote, requestId=str(uuid4()), costumeId=offer["costumeId"],
                             productVersion=offer["version"], price=offer["price"])
                result = self.client.post(path, json=order)
                self.assertEqual(result.status_code, 200, result.text[:300])
                receipt = result.json()
                for key in ("requestId", "worldId", "seasonId", "characterId", "costumeId", "price"):
                    self.assertEqual(receipt[key], order[key])
                self.assertEqual(receipt["version"], order["productVersion"])
                self.assertEqual(receipt["quantity"], offer["quantity"])
                self.assertEqual(receipt["balance"], order["balance"] - order["price"])
                self.assertEqual(self.client.post(path, json=order).json(), receipt)
            deleted = self.client.post(roster + "/open-world/delete", json=dict(
                fromPlayerId=target, characterId=target, generation=first.json()["generation"],
                confirmation=selection["nickname"]))
            self.assertEqual(deleted.status_code, 200, deleted.text[:300])
            replacement = self.client.post(roster, json=dict(selection, seasonId="trace",
                                            generation=self.client.get(roster).json()["generation"]))
            self.assertEqual(replacement.status_code, 200, replacement.text[:300])
            self.assertNotEqual(replacement.json()["user_id"], target)
            self.assertEqual(self.client.post(path, json=order).status_code, 409)
            shop = self.client.get(path).json()
            coins, costume = shop["offers"]
            self.assertEqual((shop["balance"], coins["used"], costume["used"], costume["available"]), (10,2,1,False))
            owned = self.client.get("/v2/players/me/costumes").json()["entries"]
            self.assertEqual([entry["costumeId"] for entry in owned], ["trial"])
            with connect() as db:
                saved = db.execute("SELECT data FROM game.players WHERE id=%s", (shop["characterId"],)).fetchone()
                self.assertEqual(saved["data"]["coins"], 0)

    def test_zz_world_character_lifecycle(self):
        """일회용 DB에서만 개방 설정과 완주 기록을 주입해 전용 채널과 시즌 경계를 확인한다."""
        from psycopg.types.json import Jsonb
        from app.application import costumes
        fields, worlds, series, monday, roster, selection = self.open_world_fixture("sample")
        from app.domain import world_season
        schedule = self.client.get(roster).json()["worldSeason"]
        self.assertEqual(schedule, dict(world_season.schedule(series), startYear=monday.year, annualNumber=1))
        with patch.dict(series, serviceStatus="PREPARING"):
            self.assertIsNone(self.client.get(roster).json()["worldSeason"])
        with patch("app.application.world_equipment.catalog", return_value={}):
            blocked = self.client.get(roster).json()
            self.assertEqual(blocked["worldCreation"], dict(seasonActive=True, equipmentReady=False))
            self.assertEqual(self.client.post(roster, json=selection).status_code, 409)
            self.assertEqual(self.client.get(roster).json(), blocked)
        self.enable_world_staff()
        self.check_unplayed_world_choices(fields, roster, selection)
        selection["generation"] = self.client.get(roster).json()["generation"]
        spec = series["seasons"]["initial"]
        completed = costumes.required_scenes(spec["storyId"], spec["sceneCount"])
        with connect() as db:
            db.execute("UPDATE game.players SET data=data || %s WHERE id=%s",
                       (Jsonb(dict(garamPlayback=dict(completedScenes=completed))), self.player))
        with patch("app.application.world_equipment.catalog", return_value={}):
            self.assertEqual(self.client.post(roster, json=selection).status_code, 409)
        self.assertEqual(self.client.get(roster).json()["worldCreation"], dict(seasonActive=True, equipmentReady=True))
        chosen = self.client.post(roster, json=selection)
        self.assertEqual(chosen.status_code, 200, chosen.text[:300])
        self.assertNotEqual(chosen.json()["user_id"], self.player)
        with patch("app.application.world_equipment.catalog", return_value={}):
            self.assertIsNone(self.client.get(roster).json()["worldCreation"])
        state = self.client.get("/v1/game/state").json()
        with connect() as db:
            items = db.execute("""SELECT definition_id,equipped_slot FROM game.equipment_instances
                WHERE owner_player_id=%s AND retired_at IS NULL""", (chosen.json()["user_id"],)).fetchall()
            self.assertEqual(items, [dict(definition_id="training-staff", equipped_slot=None)])
        self.assertEqual(state["channel"]["id"], "ow:sample:first:iseulon")
        self.assertEqual((state["me"]["cp"], state["me"]["sp"]), (5, 5))
        self.assertEqual((state["me"]["cpGeneral"], state["me"]["cpSeasonal"]), (5, 0))
        enter = dict(requestId=str(uuid4()), expectedVersion=state["me"]["version"])
        # 입장 시점에 시작점이 폐쇄돼도 출석과 버전을 소비하지 않아야 같은 요청으로 재시도할 수 있다.
        with patch.dict(fields["iseulon"], cells=set()):
            unavailable = self.client.post("/v1/world/enter", json=enter)
        self.assertEqual(unavailable.status_code, 409, unavailable.text[:300])
        self.assertEqual(unavailable.json()["code"], "WORLD_UNAVAILABLE")
        unchanged = self.client.get("/v1/game/state").json()["me"]
        for key in ("version", "cp", "sp", "fp", "position", "mode"):
            self.assertEqual(unchanged[key], state["me"][key])
        result = self.client.post("/v1/world/enter", json=enter)
        self.assertEqual(result.status_code, 200, result.text[:300])
        me = result.json()["state"]["me"]
        self.assertEqual((me["cp"], me["sp"]), (6, 6))
        self.assertEqual((me["cpGeneral"], me["cpSeasonal"]), (5, 1))
        self.assertEqual(self.client.post("/v1/world/enter", json=enter).json(), result.json())
        from app.loan_formation import total_cp

        first_login = result.json()["state"]["serverTime"]
        self.assertNotIn("worldPositionRecovered", result.json())
        self.check_world_social_boundary(me, series)
        start = fields["iseulon"]["spawn"]["startPoint"]
        self.assertEqual(me["position"], start)
        with connect() as db:
            db.execute("""UPDATE game.players SET data=data||%s WHERE id=%s""",
                       (Jsonb(dict(position=dict(column=-1,row=-1), lastPosition=dict(column=-2,row=-2))),
                        chosen.json()["user_id"]))
        for days, expected in ((0, 6), (1, 7)):
            command = dict(requestId=str(uuid4()), expectedVersion=me["version"])
            with patch("app.application.world_entry.database_time", return_value=first_login + days * 86400):
                repeated = self.client.post("/v1/world/enter", json=command)
            self.assertEqual(repeated.status_code, 200, repeated.text[:300])
            self.assertEqual(repeated.json().get("worldPositionRecovered", False), days == 0)
            me = repeated.json()["state"]["me"]
            self.assertEqual(me["position"], start)
            self.assertEqual(me["lastPosition"], start)
            self.assertEqual((me["cp"], me["sp"]), (expected, expected))
            with connect() as db:
                row = db.execute("SELECT data FROM game.players WHERE id=%s", (chosen.json()["user_id"],)).fetchone()
            self.assertEqual(total_cp(row["data"]), expected - 5)
        from app import world_fields
        if world_fields.CONNECTED.issubset(fields):
            self.check_world_extension(chosen.json()["user_id"], fields)
        self.check_world_tracking(chosen.json()["user_id"])
        used = self.check_equipment_preview(chosen.json()["user_id"])
        self.assertEqual(self.client.post("/v1/chat/tickets").status_code, 200)
        schedule = me["worldSeason"]
        self.assertEqual((schedule["startYear"], schedule["annualNumber"]), (monday.year, 1))
        self.assertEqual(schedule["endsAt"] - schedule["startsAt"], 112 * 86400)
        current = self.client.get("/v1/game/state").json()["me"]
        with patch("app.application.world_entry.database_time", return_value=schedule["endsAt"]):
            self.assertEqual(self.client.post("/v1/world/enter", json=enter).json(), result.json())
            fresh = dict(requestId=str(uuid4()), expectedVersion=current["version"])
            refused = self.client.post("/v1/world/enter", json=fresh)
            self.assertEqual(refused.status_code, 409, refused.text[:300])
            self.assertEqual(refused.json()["code"], "WORLD_SEASON_CLOSED")
            self.assertEqual(self.client.get("/v1/game/state").json()["me"]["version"], current["version"])
        with patch.dict(series, worldSeasonId="second"):
            self.assertEqual(self.client.post("/v1/chat/tickets").status_code, 403)
            self.assertEqual(self.client.post("/v1/world/enter", json=enter).status_code, 403)
        target = chosen.json()["user_id"]
        with patch.dict(series, worldSeasonId="second", worldSeasonStartsAt=schedule["endsAt"]):
            parcel, claim = self.check_world_transition(target, used, fields, worlds, series)
        generation = self.client.get(roster).json()["generation"]
        self.assertGreater(generation, chosen.json()["generation"])
        deleted = self.client.post(roster + "/open-world/delete", json=dict(
            fromPlayerId=target, characterId=target, generation=generation, confirmation="wanderer"))
        self.assertEqual(deleted.status_code, 200, deleted.text[:300])
        self.assertEqual(deleted.json()["user_id"], self.player)
        for base in ("/v2/accounts/me/parcels", "/v1/game/guilds/iseulon/parcels"):
            self.assertEqual(self.client.post(f"{base}/{parcel}/claim", json=claim).status_code, 409)

        from app.repositories.season_goals import account_statement
        with connect() as db:
            evidence = db.execute(
                "SELECT goal,source_id FROM game.world_season_evidence WHERE player_id=%s AND goal='cities'", (target,)
            ).fetchall()
            self.assertEqual(evidence, [dict(goal="cities", source_id="iseulon")])
            report = account_statement(db, "sample", "first", self.player)
            # 삭제한 전용 캐릭터들이 방문한 두 도시를 계정 단위로 한 번씩 집계한다.
            self.assertEqual(report["goals"]["cities"], dict(count=2, required=3, points=0))
            self.assertEqual(account_statement(db, "sample", "next", self.player)["goals"]["cities"]["count"], 0)

        # 완주한 가람의 보너스를 미플레이 캐릭터에 넘기지 않는다.
        choices = self.client.get(roster).json()
        self.assertCountEqual([item["seasonId"] for item in choices["unplayedWorldCharacters"]],
                              ["trace", "saenyeok", "feinn"])
        unplayed = dict(selection, seasonId="feinn", generation=choices["generation"])
        fresh = self.client.post(roster, json=unplayed)
        self.assertEqual(fresh.status_code, 200, fresh.text[:300])
        me = self.client.get("/v1/game/state").json()["me"]
        self.assertEqual(me["worldSourceStory"], "feinn")
        self.assertEqual(me["protagonistNames"], dict(ko="wanderer", en="wanderer"))
        self.assertEqual((me["cp"], me["sp"], me["cpGeneral"], me["cpSeasonal"]), (3, 3, 3, 0))
        self.assertEqual(len(self.client.get(roster).json()["characters"]), 2)

        pid = fresh.json()["user_id"]
        town, returned = self.check_world_city_return(fields, pid, me["version"])
        self.check_world_city_travel(fields, pid, town, returned)

    def check_world_social_boundary(self, me, series):
        """같은 이슬온의 스토리 전투·대화는 월드 채널에 공개하지 않는다."""
        from app.postgres_game_combat import FORMAT
        from psycopg.types.json import Jsonb
        from starlette.websockets import WebSocketDisconnect

        bid = str(uuid4())
        battle = dict(id=bid, format=FORMAT, channel="iseulon", mapId="iseulon", status="ACTIVE",
                      participants=[self.player], monsterId="opponent", storySceneId="scene")
        with connect() as db:
            db.execute("INSERT INTO game.battles(id,channel,data) VALUES (%s,%s,%s)",
                       (bid, battle["channel"], Jsonb(battle)))
            db.execute("UPDATE game.channels SET data=data||%s WHERE id=%s",
                       (Jsonb(dict(messages=[dict(id=bid, text="story only")])), battle["channel"]))
        root = "/v1/game/spectating/"
        watch = dict(requestId=str(uuid4()), expectedVersion=me["version"],
                     battleId=bid, monsterId=battle["monsterId"])
        state = self.client.get("/v1/game/state").json()
        self.assertNotIn(bid, str(state))
        denied = self.client.post(root+"join", json=watch)
        self.assertEqual(denied.json()["code"], "SPECTATING_UNAVAILABLE", denied.text[:300])
        self.assertEqual(self.client.get(root+bid+"/messages").status_code, 403)
        chat = dict(requestId=str(uuid4()), expectedVersion=me["version"], battleId=bid, text="hello")
        self.assertEqual(self.client.post(root+"messages", json=chat).status_code, 403)
        with self.client.websocket_connect("/v1/chat/realtime") as ws:
            ws.send_json(self.chat_hello())
            frame = ws.receive_json()
            self.assertEqual(frame["room"], "map:ow:sample:first:iseulon")
            self.assertNotIn(bid, str(frame))
        ticket = self.chat_hello()
        with patch.dict(series, worldSeasonId="second"):
            denied = self.client.post(root+"join", json=watch)
            self.assertEqual(denied.json()["code"], "WORLD_UNAVAILABLE", denied.text[:300])
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect("/v1/chat/realtime") as ws:
                    ws.send_json(ticket)
                    ws.receive_json()
        after = self.client.get("/v1/game/state").json()
        self.assertEqual(after["me"]["version"], me["version"])
        self.assertIsNone(after["spectating"])

    def check_world_city_return(self, fields, pid, version):
        """첫 접속 후 다른 도시에서 종료한 저장본을 재현한다. 시작 도시로 돌아가지 않는다."""
        from app.application import world_entry
        from psycopg.types.json import Jsonb

        path = "/v1/world/enter"
        first = self.client.post(path, json=dict(expectedVersion=version, requestId=str(uuid4())))
        self.assertEqual(first.status_code, 200, first.text[:300])
        initial = first.json()["state"]
        me = initial["me"]
        self.assertEqual(initial["channel"]["id"], "ow:sample:first:iseulon")
        self.assertEqual(me["position"], fields["iseulon"]["spawn"]["startPoint"])
        self.assertEqual((me["cp"], me["sp"]), (4, 4))
        self.assertEqual((me["cpGeneral"], me["cpSeasonal"]), (3, 1))
        with connect() as db:
            channels = db.execute("""SELECT id,data->>'mapDefinitionId' AS map FROM game.channels
                WHERE id LIKE 'ow:sample:first:%' AND data->>'status'='OPEN' ORDER BY id""").fetchall()
            town = next(r for r in channels if r["map"] != "iseulon" and fields[r["map"]].get("town")
                        and any(f.get("facilityId") == r["map"] + "-workshop"
                                for f in fields[r["map"]].get("facilities", [])))
            field = fields[town["map"]]
            start = field["spawn"]["startPoint"]
            cells = (dict(column=x, row=y) for x,y in sorted(field["cells"]))
            saved = next(pos for pos in cells if pos != start and world_entry.can_resume(field, pos))
            change = dict(mode="LOBBY", lastMapId=town["map"], position=start, lastPosition=saved)
            db.execute("UPDATE game.players SET channel=%s,data=data||%s WHERE id=%s",
                       (town["id"], Jsonb(change), pid))
        command = dict(expectedVersion=me["version"], requestId=str(uuid4()))
        self.login()
        resumed = self.client.post(path, json=command)
        self.assertEqual(resumed.status_code, 200, resumed.text[:300])
        self.assertNotIn("worldPositionRecovered", resumed.json())
        state = resumed.json()["state"]
        self.assertEqual(state["channel"]["id"], town["id"])
        self.assertEqual(state["me"]["position"], saved)
        self.assertEqual((state["me"]["cp"], state["me"]["sp"]), (4, 4))

        returned = self.check_world_position_recovery(field, pid, state, path)
        return town, returned

    def check_world_position_recovery(self, field, pid, state, path):
        """저장 칸이 사라지거나 고립된 경우 같은 도시에서만 복구하고 실패한 요청은 재시도한다."""
        from app.application import world_entry
        from psycopg.types.json import Jsonb

        me = state["me"]
        saved = me["position"]
        x, y = saved["column"], saved["row"]
        start = field["spawn"]["startPoint"]
        walls = {frozenset(((x, y), (x + dx, y + dy))) for dx, dy in world_entry.NEIGHBORS}
        for terrain in (dict(cells=field["cells"] - {(x, y)}), dict(edges=field["edges"] | walls)):
            lobby = dict(mode="LOBBY", position=start, lastPosition=saved)
            with connect() as db:
                before = db.execute("UPDATE game.players SET data=data||%s WHERE id=%s RETURNING data",
                                    (Jsonb(lobby), pid)).fetchone()["data"]
            command = dict(expectedVersion=me["version"], requestId=str(uuid4()))
            with patch.dict(field, **terrain):
                self.assertFalse(world_entry.can_resume(field, saved))
                with patch.dict(field, cells={(start["column"], start["row"])}):
                    blocked = self.client.post(path, json=command)
                    self.assertEqual(blocked.status_code, 409, blocked.text[:300])
                    self.assertEqual(blocked.json()["code"], "WORLD_UNAVAILABLE")
                with connect() as db:
                    after = db.execute("SELECT data FROM game.players WHERE id=%s", (pid,)).fetchone()["data"]
                self.assertEqual(after, before)
                recovered = self.client.post(path, json=command)
                self.assertEqual(recovered.status_code, 200, recovered.text[:300])
                result = recovered.json()
                self.assertIs(result["worldPositionRecovered"], True)
                self.assertEqual(result["state"]["channel"]["id"], state["channel"]["id"])
                me = result["state"]["me"]
                self.assertEqual(me["position"], start)
                self.assertEqual((me["cp"], me["sp"]), (4, 4))
                self.assertEqual(self.client.post(path, json=command).json(), result)
        return me

    def check_world_city_travel(self, fields, pid, town, me):
        """인접 지역 출구에서 출발해 도시 안에서는 실제 이동 요청만 사용한다."""
        from psycopg.types.json import Jsonb

        city = town["map"]
        field = fields[city]
        alternative = town["id"] + "-second"
        with connect() as db:
            channels = db.execute("""SELECT id,data->>'mapDefinitionId' AS map FROM game.channels
                WHERE id LIKE 'ow:sample:first:%' AND data->>'status'='OPEN' ORDER BY id""").fetchall()
            source, gate = next((row, g) for row in channels if not fields[row["map"]].get("town")
                                for g in fields[row["map"]]["connections"] if g["target"] == city)
            resources = dict(position=dict(column=gate["column"], row=gate["row"]), coins=100,
                             materials=dict(hide=6), refinedMaterials={"tanned-leather-low": 4},
                             citizenships=[], travelerPermits=[])
            db.execute("UPDATE game.players SET channel=%s,data=data||%s WHERE id=%s",
                       (source["id"], Jsonb(resources), pid))
            db.execute("INSERT INTO game.channels(id,data) SELECT %s,data FROM game.channels WHERE id=%s",
                       (alternative, town["id"]))
            db.execute("INSERT INTO game.channel_directory(channel_id,map_definition_id,address) VALUES (%s,%s,'city23')",
                       (alternative, city))

        def submit(path, **args):
            body = dict(requestId=str(uuid4()), expectedVersion=me["version"], **args)
            return self.client.post(path, json=body)

        for path, args, expected in (
            ("/v1/maps/transitions", dict(connectionId=gate["id"]), town["id"]),
            ("/v1/channels/joins", dict(channelId=alternative), alternative),
            ("/v1/world/enter", {}, alternative),
        ):
            if not args:
                # 저장된 위치와 채널을 유지하고 접속만 종료한 상태를 재현한다.
                with connect() as db:
                    db.execute("""UPDATE game.players SET data=data||'{"mode":"LOBBY"}' WHERE id=%s""", (pid,))
            with patch("app.postgres_game_population.CAPACITY", 0):
                refused = submit(path, **args)
                self.assertEqual(refused.json()["code"], "CHANNEL_FULL", refused.text[:300])
            response = submit(path, **args)
            self.assertEqual(response.status_code, 200, response.text[:300])
            state = response.json()["state"]
            self.assertEqual(state["channel"]["id"], expected)
            if expected == alternative:
                self.assertEqual(state["me"]["position"], me["position"])
            me = state["me"]
            with connect() as db:
                data = db.execute("SELECT data FROM game.players WHERE id=%s", (pid,)).fetchone()["data"]
                self.assertEqual((data["coins"], data["travelerPermits"], data["citizenships"]), (100, [], []))

        facility = city + "-workshop"
        entrance = next(f["entrance"] for f in field["facilities"] if f.get("facilityId") == facility)
        shop = f"/v1/game/workshops/{facility}/"
        self.assertEqual(self.client.get(shop+"refining-catalog").status_code, 409)
        from time import sleep
        for step in self.city_steps(field, me["position"], entrance):
            sleep(0.26)
            moved = submit("/v1/game/moves", position=step)
            self.assertEqual(moved.status_code, 200, moved.text[:300])
            me = moved.json()["state"]["me"]
        self.assertEqual(me["position"], entrance)
        self.check_world_workshop(pid, shop)

    def city_steps(self, field, start, entrance):
        from collections import deque
        from app.field_movement import can_step

        queue = deque([(start, [])])
        seen = {(start["column"], start["row"])}
        while queue:
            pos, steps = queue.popleft()
            if pos == entrance:
                return steps
            for dx, dy in ((0,1), (0,-1), (1,0), (-1,0)):
                cell = pos["column"] + dx, pos["row"] + dy
                if cell in seen or cell not in field["cells"]:
                    continue
                step = dict(column=cell[0], row=cell[1])
                if can_step(field, pos, step):
                    seen.add(cell)
                    queue.append((step, steps + [step]))
        self.fail("도시 입구에서 공방까지 이동할 수 없습니다.")

    def check_world_workshop(self, pid, shop):
        """복귀한 비시민은 견적을 볼 수 있지만 계약 접수로 자원을 소비할 수 없다."""
        with connect() as db:
            before = db.execute("SELECT data FROM game.players WHERE id=%s", (pid,)).fetchone()["data"]
            self.assertEqual(before["coins"], 100)

        refine = dict(collectionId="hide", quantity=2, grade="low")
        craft = dict(kind="craft", targetId="leather-vest", quantity=1,
                     materialInputs=[dict(materialId="tanned-leather-low", quantity=4)])
        for endpoint, args, quote in (
            ("refining-contracts", refine, self.client.get(shop+"refining-quote", params=refine)),
            ("contracts", craft, self.client.post(shop+"production-quote", json=craft)),
        ):
            self.assertEqual(quote.status_code, 200, quote.text[:300])
            order = dict(args, expectedVersion=before["version"], requestId=str(uuid4()),
                         quoteToken=quote.json()["quoteToken"])
            denied = self.client.post(shop+endpoint, json=order)
            self.assertEqual(denied.status_code, 403, denied.text[:300])
            self.assertEqual(denied.json()["code"], "FACILITY_ACCESS_REQUIRED")
            with connect() as db:
                after = db.execute("SELECT data FROM game.players WHERE id=%s", (pid,)).fetchone()["data"]
                self.assertEqual(after, before)
                self.assertFalse(db.execute("""SELECT 1 FROM game.refining_contracts WHERE owner_player_id=%s
                    UNION ALL SELECT 1 FROM game.equipment_craft_contracts WHERE owner_player_id=%s""",
                    (pid, pid)).fetchall())

    def check_equipment_preview(self, pid):
        from app.postgres_game_inventory import catalog
        from psycopg.types.json import Jsonb

        path = "/v1/world/equipment-preview"
        spec = catalog()["craft"]["leather-vest"]
        used, other = str(uuid4()), str(uuid4())
        with connect() as db:
            for iid in (used,other):
                db.execute("""INSERT INTO game.equipment_instances
                    (id,owner_player_id,definition_id,definition_version,definition_snapshot,current_durability,
                     max_durability,created_at,origin_contract_id)
                     VALUES (%s,%s,'leather-vest',%s,%s,12,60,1,%s)""",
                    (iid,pid,spec["version"],Jsonb(spec),str(uuid4())))
            db.execute("""INSERT INTO game.world_equipment_use VALUES ('sample','first',%s,'trial',2,%s,false)""",
                       (pid,Jsonb([dict(instanceId=used,definitionId="leather-vest")])))

        response = self.client.post(path,json=dict(instanceIds=[used]))
        self.assertEqual(response.status_code,200,response.text[:300])
        items = response.json()["candidates"]
        self.assertEqual(len(items),2)
        item, = [row for row in items if "battleId" in row]
        lens, = [row for row in items if "surveyId" in row]
        self.assertEqual(lens["weightG"],180)
        self.assertEqual((item["instanceId"], item["currentDurability"]), (used,12))
        self.assertEqual(response.json()["selectedWeightG"],spec["weightG"])
        for ids in ([used,used],[other]):
            self.assertEqual(self.client.post(path,json=dict(instanceIds=ids)).status_code,409)
        with connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM game.world_equipment_transfers WHERE player_id=%s",
                                         (pid,)).fetchone())
        return used

    def confirm_from_replacement_session(self, path, orders, *, refresh_generation=False):
        """기존 기기가 인증을 통과한 직후 새 기기로 로그인하고 잠금 이후의 재인증을 검증한다."""
        from threading import Barrier, Event
        from app.application import sessions

        previous_device = TestClient(self.client.app)
        self.addCleanup(previous_device.close)
        previous_device.headers.update(self.client.headers)
        authenticated = Event()
        resume = Event()
        authenticate = sessions.authenticate
        ready = Barrier(2)

        def pause_first_authentication(db, token):
            session = authenticate(db, token)
            if not authenticated.is_set():
                authenticated.set()
                if not resume.wait(timeout=20):
                    raise TimeoutError("새 기기 로그인 대기 시간 초과")
            return session

        def submit_choice(order):
            ready.wait(timeout=10)
            return self.client.post(path, json=order)

        with patch.object(sessions, "authenticate", pause_first_authentication), ThreadPoolExecutor(max_workers=3) as pool:
            previous = pool.submit(previous_device.post, path, json=orders[0])
            try:
                self.assertTrue(authenticated.wait(timeout=10))
                self.login()
                if refresh_generation:
                    generation = self.client.get(path).json()["generation"]
                    for order in orders:
                        order["generation"] = generation
                attempts = [pool.submit(submit_choice, order) for order in orders]
            finally:
                resume.set()
            rejected = previous.result(timeout=20)
            self.assertEqual(rejected.status_code, 401)
            self.assertEqual(rejected.json()["code"], "SESSION_EXPIRED")
            responses = [attempt.result(timeout=20) for attempt in attempts]
        for order in orders:
            self.assertEqual(previous_device.post(path, json=order).status_code, 401)
        return responses

    def check_world_transition(self, pid, used, fields, worlds, series):
        from app.application import season_start, season_points, inheritance_choice
        from app.postgres_game_world import initialize
        from app.domain.world_season import DURATION
        now = series["worldSeasonStartsAt"]
        from psycopg.types.json import Jsonb
        parcel = str(uuid4())
        with connect() as db:
            initialize(db, worlds)
            attachments = [dict(kind="money", amountP=99), dict(kind="costume", costumeId="permanent"),
                           dict(kind="money", amountP=50)]
            scopes = [dict(scope="season", playerId=pid, worldId="sample", seasonId="first"),
                      dict(scope="account", playerId=None),
                      dict(scope="season", playerId=None, worldId="sample", seasonId="third")]
            db.execute("""INSERT INTO game.system_parcels
                    (id,source_key,player_id,owner_id,content_hash,attachments,attachment_scopes,sent_at,expires_at,status)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'STORED')""",
                    (parcel,parcel,pid,self.player,'1'*64,Jsonb(attachments),Jsonb(scopes),now-120,now+DURATION+86400))
        self.check_recovery_windows(pid, used, series, fields, worlds)
        with worker_connection() as worker, patch.object(season_points, "database_time", return_value=now), patch.object(
                season_start, "database_time", return_value=now), patch.object(season_start, "policy", return_value=(series, {})):
            season_points.tick(worker)
            self.assertGreaterEqual(season_start.tick(worker, fields), 1)
        me = self.client.get("/v1/game/state").json()["me"]
        self.assertEqual(me["worldSourceStory"], "initial")
        self.assertEqual(me["worldInheritance"]["sourceSeasonId"], "first")
        self.assertEqual(self.client.get("/v1/world/season-shop").status_code, 409)
        with patch("app.application.world_entry.database_time", return_value=now):
            enter = dict(requestId=str(uuid4()), expectedVersion=me["version"])
            self.assertEqual(self.client.post("/v1/world/enter", json=enter).status_code, 409)
        with patch("app.application.season_equipment.database_time", return_value=now-1):
            waiting = self.client.post("/v1/world/equipment-preview", json=dict(instanceIds=[used]))
            self.assertEqual(waiting.json(), dict(settlementPending=True))
        with patch("app.application.season_equipment.database_time", return_value=now):
            preview = self.client.post("/v1/world/equipment-preview", json=dict(instanceIds=[used])).json()
        self.assertTrue(preview["fitsBag"] and all(row["canEquip"] for row in preview["candidates"]))
        lens, = [row for row in preview["candidates"] if "surveyId" in row]
        selected = [used,lens["instanceId"]]
        self.assertIsNotNone(preview["maxAp"])
        path = "/v1/world/inheritance"
        body = dict(characterId=pid, instanceIds=selected, sourceSeasonId="first", targetSeasonId="second",
                    expectedVersion=me["version"], requestId=str(uuid4()), skip=False)
        with patch.object(inheritance_choice, "database_time", return_value=now), patch.object(
                inheritance_choice, "policy", return_value=(series, {})):
            from app.postgres_game_entry import InheritanceChoice
            with api_connection() as db, db.transaction(force_rollback=True):
                player = db.execute("SELECT * FROM game.players WHERE id=%s FOR UPDATE", (pid,)).fetchone()
                skip = InheritanceChoice(**dict(body, skip=True, instanceIds=[]))
                receipt = inheritance_choice.confirm(db, self.player, player, skip)
                self.assertEqual(receipt["instanceIds"], [])
                self.assertIsNone(db.execute("""SELECT id FROM game.equipment_instances
                    WHERE owner_player_id=%s AND retired_at IS NULL AND definition_id<>'training-staff'""", (pid,)).fetchone())
            for change in (dict(skip=True), dict(instanceIds=[]), dict(expectedVersion=0), dict(instanceIds=[used, used])):
                self.assertEqual(self.client.post(path, json=dict(body, **change)).status_code, 409)
            # 서로 다른 요청 번호로 같은 장비를 동시에 확정한다. 승자의 재전송만 영수증을 받는다.
            orders = [body, dict(body, requestId=str(uuid4()), instanceIds=list(reversed(selected)))]
            responses = self.confirm_from_replacement_session(path, orders)
            self.assertCountEqual([response.status_code for response in responses], [200, 409])
            for order, response in zip(orders, responses):
                replay = self.client.post(path, json=order)
                self.assertEqual(replay.status_code, response.status_code)
                self.assertEqual(replay.json(), response.json())
                if response.status_code == 200:
                    self.assertEqual(response.json()["instanceIds"], order["instanceIds"])
                    changed = dict(order, instanceIds=[used])
                    self.assertEqual(self.client.post(path, json=changed).status_code, 409)
                else:
                    self.assertEqual(response.json()["code"], "STATE_CHANGED")
        with connect() as db:
            transfers = db.execute("""SELECT instance_id FROM game.world_equipment_transfers
                WHERE player_id=%s AND target_season_id='second'""", (pid,)).fetchall()
            self.assertCountEqual([row["instance_id"] for row in transfers], selected)
            receipts = db.execute("""SELECT receipt FROM game.world_inheritance_choices
                WHERE player_id=%s AND target_season_id='second'""", (pid,)).fetchall()
            self.assertEqual(len(receipts), 1)
            self.assertCountEqual(receipts[0]["receipt"]["instanceIds"], selected)
            rows = db.execute("""SELECT id,current_durability,equipped_slot FROM game.equipment_instances
                                 WHERE owner_player_id=%s AND retired_at IS NULL AND definition_id<>'training-staff'""", (pid,)).fetchall()
            self.assertCountEqual(rows,[dict(id=used,current_durability=12,equipped_slot=None),
                                        dict(id=lens["instanceId"],current_durability=17,equipped_slot=None)])


        self.check_season_shop(pid, series, now)
        body, receipt = self.check_parcel_transition(pid, parcel, now)
        later = now + DURATION
        with patch.dict(series, worldSeasonId="third", worldSeasonStartsAt=later):
            with connect() as db:
                initialize(db, worlds)
            with worker_connection() as worker, patch.object(season_points, "database_time", return_value=later), patch.object(
                    season_start, "database_time", return_value=later), patch.object(season_start, "policy", return_value=(series, {})):
                season_points.tick(worker)
                self.assertGreaterEqual(season_start.tick(worker, fields), 1)
            with patch("app.application.season_equipment.database_time", return_value=later):
                preview = self.client.post("/v1/world/equipment-preview", json=dict(instanceIds=[])).json()
            self.assertEqual(preview["candidates"], [])
            me = self.client.get("/v1/game/state").json()["me"]
            with patch.object(inheritance_choice, "database_time", return_value=later), patch.object(
                    inheritance_choice, "policy", return_value=(series, {})):
                skip = dict(characterId=pid, instanceIds=[], sourceSeasonId="second", targetSeasonId="third",
                            expectedVersion=me["version"], requestId=str(uuid4()), skip=True)
                self.assertEqual(self.client.post(path, json=skip).status_code, 200)
            self.check_shop_after_rollover(series, later, pid)
            self.check_later_parcel(pid, parcel, later, body, receipt)
        return parcel, body

    def check_recovery_windows(self, pid, used, series, fields, worlds):
        from app.application import season_points, season_start, season_equipment, inheritance_choice
        from app.domain.world_season import DURATION, DAY
        from app.postgres_game_entry import InheritanceChoice
        from app.postgres_game_world import initialize

        start = series["worldSeasonStartsAt"]
        end = start + DURATION
        for prepared in (start, end-2*DAY, None, start+1):
            with connect() as db, db.transaction(force_rollback=True):
                with patch.dict(series, worldSeasonId="third", worldSeasonStartsAt=end):
                    initialize(db, worlds)
                db.execute("SET LOCAL ROLE sample_worker")
                if prepared is not None:
                    with patch.object(season_points,"database_time",return_value=prepared), patch.object(
                            season_start,"database_time",return_value=prepared), patch.object(
                            season_start,"policy",return_value=(series,{})):
                        season_points.tick(db)
                        self.assertGreaterEqual(season_start.tick(db,fields),1)
                if prepared == start+1:
                    self.check_choice_outage(db,pid,series,end,fields)
                if prepared is not None:
                    db.execute("SET LOCAL ROLE sample_api")
                    ending = db.execute("SELECT * FROM game.players WHERE id=%s", (pid,)).fetchone()
                    before_close = season_equipment.preview(db, ending, [used], now=end-1)
                    self.assertEqual(before_close["targetSeasonId"], "second")
                    for selection in ([], [used]):
                        self.assertEqual(season_equipment.preview(db, ending, selection, now=end),
                                         dict(settlementPending=True))
                    db.execute("SET LOCAL ROLE sample_worker")
                with patch.dict(series,worldSeasonId="third",worldSeasonStartsAt=end), patch.object(
                        season_points,"database_time",return_value=end), patch.object(
                        season_start,"database_time",return_value=end), patch.object(
                        season_start,"policy",return_value=(series,{})), patch.object(
                        inheritance_choice,"policy",return_value=(series,{})):
                    season_points.tick(db)
                    self.assertGreaterEqual(season_start.tick(db,fields),1)
                    self.assertEqual(season_start.tick(db,fields),0)
                    db.execute("SET LOCAL ROLE sample_api")
                    player = db.execute("SELECT * FROM game.players WHERE id=%s FOR UPDATE",(pid,)).fetchone()
                    preview = season_equipment.preview(db,player,[],now=end)
                    if prepared == start:
                        self.assertTrue(preview["choiceExpired"])
                        self.assertEqual(preview["candidates"],[])
                        self.assertEqual(preview["sourceSeasonId"],"second")
                        continue
                    deadline = end + (7 if prepared is None else 6 if prepared == start+1 else 5)*DAY
                    self.assertEqual(preview["choiceEndsAt"],deadline)
                    self.assertEqual(preview["sourceSeasonId"],"first")
                    self.assertIn(used,[item["instanceId"] for item in preview["candidates"]])
                    self.assertEqual(season_equipment.preview(db,player,[],now=deadline)["candidates"],[])
                    body = InheritanceChoice(characterId=pid, instanceIds=[used], sourceSeasonId="first",
                        targetSeasonId="third",expectedVersion=player["data"]["version"],requestId=str(uuid4()),skip=False)
                    from app.rule_errors import RuleError
                    with patch.object(inheritance_choice,"database_time",return_value=deadline), self.assertRaises(RuleError):
                        inheritance_choice.confirm(db,self.player,player,body)
                    with patch.object(inheritance_choice,"database_time",return_value=deadline-1):
                        saved = inheritance_choice.confirm(db,self.player,player,body)
                        self.assertEqual(saved["instanceIds"],[used])
                        self.assertEqual(inheritance_choice.confirm(db,self.player,player,body),saved)
                    self.assertEqual(db.execute("SELECT current_durability FROM game.equipment_instances WHERE id=%s AND retired_at IS NULL",
                                                (used,)).fetchone()["current_durability"],12)

    def check_choice_outage(self, db, pid, series, end, fields):
        from app import choice_outage_admin as admin
        from app.application import season_equipment, season_start, season_points, inheritance_choice
        from app.domain.world_season import DAY
        from app.postgres_game_entry import InheritanceChoice
        from app.rule_errors import RuleError

        key = ("sample","second",self.player,"test-incident")
        since = end-3*DAY
        with self.assertRaises(psycopg.errors.InsufficientPrivilege), db.transaction():
            db.execute("DELETE FROM game.world_choice_outages")
        db.execute("RESET ROLE")
        with patch.object(admin,"database_time",return_value=since+60):
            opened = admin.change(db,"open",*key,since)
            self.assertEqual(admin.change(db,"open",*key,since),opened)
            with self.assertRaises(ValueError):
                admin.change(db,"open",*key,since+1)
        db.execute("SET LOCAL ROLE sample_api")
        with self.assertRaises(psycopg.errors.InsufficientPrivilege), db.transaction():
            db.execute("UPDATE game.world_choice_outages SET restored_at=NULL")
        player = db.execute("SELECT * FROM game.players WHERE id=%s FOR UPDATE",(pid,)).fetchone()
        self.assertTrue(season_equipment.preview(db,player,[],now=since+100)["choiceSuspended"])
        body = InheritanceChoice(characterId=pid,instanceIds=[],sourceSeasonId="first",targetSeasonId="second",
                                 expectedVersion=player["data"]["version"],requestId=str(uuid4()),skip=True)
        with patch.object(inheritance_choice,"database_time",return_value=since+100), patch.object(
                inheritance_choice,"policy",return_value=(series,{})), self.assertRaises(RuleError):
            inheritance_choice.confirm(db,self.player,player,body)
        with db.transaction(force_rollback=True), patch.dict(series,worldSeasonId="third",worldSeasonStartsAt=end), patch.object(
                season_points,"database_time",return_value=end), patch.object(
                season_start,"database_time",return_value=end), patch.object(season_start,"policy",return_value=(series,{})):
            db.execute("SET LOCAL ROLE sample_worker")
            season_points.tick(db)
            season_start.tick(db,fields)
            self.assertEqual(db.execute("SELECT data FROM game.players WHERE id=%s",(pid,)).fetchone()["data"]["worldSeasonId"],"second")
        db.execute("RESET ROLE")
        with db.transaction(force_rollback=True), patch.object(admin,"database_time",return_value=end+DAY):
            from app.repositories.choice_outages import effective_window
            from app.domain.world_season import choice_window
            admin.change(db,"restore",*key)
            original = effective_window(db, pid, player["data"])
            following = choice_window("second", end, end+DAY, original)
            self.assertEqual(following["choiceEndsAt"], end+8*DAY)
            with self.assertRaises(ValueError):
                admin.change(db,"open",*key[:3],"overlap",since+100)
        with patch.object(admin,"database_time",return_value=end-DAY):
            restored = admin.change(db,"restore",*key)
            self.assertEqual(restored["restored_at"],end-DAY)
        with patch.object(admin,"database_time",return_value=end-1):
            self.assertEqual(admin.change(db,"restore",*key),restored)
        db.execute("SET LOCAL ROLE sample_api")
        latest = db.execute("SELECT * FROM game.players WHERE id=%s",(pid,)).fetchone()
        self.assertEqual(latest["data"]["version"],player["data"]["version"]+1)
        self.assertEqual(season_equipment.preview(db,latest,[],now=end-1)["choiceEndsAt"],end+6*DAY)
        db.execute("SET LOCAL ROLE sample_worker")

    def check_parcel_transition(self, pid, parcel, now):
        from app.application import costumes, parcels, mailbox
        base = "/v2/accounts/me/parcels"
        path = f"{base}/{parcel}/claim"
        series, rules = costumes.policy()
        outfits = dict(rules, costumes=dict(rules["costumes"], permanent=rules["costumes"][rules["defaultCostumeId"]]))
        with patch.object(costumes, "policy", return_value=(series, outfits)), patch.object(
                parcels, "database_time", return_value=now), patch.object(mailbox, "database_time", return_value=now):
            page = self.client.get(base).json()
            entry, = page["entries"]
            self.assertEqual(entry["attachmentStates"], ["ended","ready","review"])
            body = dict(expectedVersion=page["playerVersion"])
            self.assertEqual(self.client.post(path, json=body).status_code, 409)
            body.update(playerId=pid, requestId=str(uuid4()), attachmentNumbers=[2])
            self.assertEqual(self.client.post(path, json=dict(body,attachmentNumbers=[1,2])).status_code,409)
            response = self.client.post(path,json=body)
            self.assertEqual(response.status_code,200,response.text[:300])
            receipt = response.json()["receipt"]
            self.assertEqual(receipt["attachments"], [entry["attachments"][1]])
            self.assertEqual(self.client.get(base).json()["entries"][0]["attachmentStates"], ["ended","paid","review"])
            self.assertEqual(self.client.post(path,json=dict(body,attachmentNumbers=[3])).status_code,409)
            with connect() as db:
                self.assertEqual(db.execute("SELECT data FROM game.players WHERE id=%s",(pid,)).fetchone()["data"]["coins"],20)
            self.assertEqual(self.client.post(path,json=body).json()["receipt"],receipt)
            self.assertEqual(self.client.post(path,json=dict(body,requestId=str(uuid4()))).status_code,409)
            return body, receipt

    def check_later_parcel(self, pid, parcel, now, body, receipt):
        from app.application import parcels, mailbox
        base = "/v2/accounts/me/parcels"
        path = f"{base}/{parcel}/claim"
        with patch.object(parcels, "database_time", return_value=now), patch.object(mailbox, "database_time", return_value=now):
            page = self.client.get(base).json()
            self.assertEqual(page["entries"][0]["attachmentStates"], ["ended","paid","ready"])
            self.assertEqual(self.client.post(path, json=body).json()["receipt"], receipt)
            fresh = dict(body, expectedVersion=page["playerVersion"], requestId=str(uuid4()), attachmentNumbers=[3])
            self.assertEqual(self.client.post(path, json=dict(fresh, attachmentNumbers=[2,3])).status_code,409)
            result = self.client.post(path, json=fresh)
            self.assertEqual(result.status_code,200,result.text[:300])
            self.assertEqual(result.json()["receipt"]["attachments"], [dict(kind="money",amountP=50)])
            self.assertEqual(result.json()["state"]["me"]["coins"],50)
            self.assertFalse(self.client.get(base).json()["entries"])
        with patch.object(parcels,"database_time",return_value=now+86400):
            for command, saved in ((body,receipt),(fresh,result.json()["receipt"])):
                self.assertEqual(self.client.post(path,json=command).json()["receipt"],saved)
        with connect() as db:
            self.assertEqual(db.execute("SELECT count(*) AS n FROM game.account_costumes WHERE owner_id=%s",
                                        (self.player,)).fetchone()["n"],2)

    def check_shop_after_rollover(self, series, now, pid):
        from app import costume_policy
        from app.application import season_shop

        rules = costume_policy.policy()[1]
        default = rules["costumes"][rules["defaultCostumeId"]]
        sale = dict(rules, costumes=dict(rules["costumes"], trial=default))
        with (patch.dict(series, seasonShopCostumes={"third":["trial"]}),
              patch.object(costume_policy, "policy", return_value=(series, sale)),
              patch.object(season_shop, "database_time", return_value=now)):
            response = self.client.get("/v1/world/season-shop")
            self.assertEqual(response.status_code, 200, response.text[:300])
            shop = response.json()
            coins, costume = shop["offers"]
            self.assertEqual((shop["balance"], coins["used"], costume["used"], costume["available"]), (10,0,0,False))
            with connect() as db:
                data = db.execute("SELECT data FROM game.players WHERE id=%s", (pid,)).fetchone()["data"]
                self.assertEqual(data["coins"], 0)

    def check_season_shop(self, pid, series, now):
        from app import costume_policy
        from app.application import season_shop
        path = "/v1/world/season-shop"
        with connect() as db:
            db.execute("""UPDATE game.world_season_awards SET points=100,
                          statement=jsonb_set(statement,'{total}','100')
                          WHERE world_id='sample' AND season_id='first' AND owner_id=%s""", (self.player,))
        outfits = costume_policy.policy()[1]
        default = outfits["costumes"][outfits["defaultCostumeId"]]
        sale = dict(outfits, costumes=dict(outfits["costumes"], trial=default, adult=dict(default, minimumRequiredAge=18)))
        with patch.dict(series, seasonShopCostumes={"second":["trial","adult","missing"]}), patch.object(
                costume_policy, "policy", return_value=(series, sale)), patch.object(season_shop, "database_time", return_value=now):
            for index, balance in enumerate((100,80,60)):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200, response.text[:300])
                quote = response.json()
                coin, outfit = quote.pop("offers")
                self.assertEqual((coin["used"], outfit["costumeId"], quote["balance"]), (index,"trial",balance))
                body = dict(quote, requestId=str(uuid4()), costumeId=None, productVersion=1, price=20)
                for change in (dict(price=1), dict(seasonId="first"), dict(balance=0), dict(costumeId="adult",price=50)):
                    self.assertEqual(self.client.post(path,json=dict(body, **change)).status_code,409)
                if index == 2:
                    self.assertEqual(self.client.post(path,json=body).status_code,409)
                    body.update(costumeId="trial",price=50,productVersion=outfit["version"])
                if index == 2:
                    from app.postgres_game_entry import ShopOrder
                    with self.assertRaisesRegex(RuntimeError, "rollback"), api_connection() as db:
                        locked = db.execute("SELECT * FROM game.players WHERE id=%s FOR UPDATE", (pid,)).fetchone()
                        season_shop.purchase(db, self.player, locked, ShopOrder(**body))
                        raise RuntimeError("rollback")
                    self.assertEqual(self.client.get(path).json()["balance"], 60)
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=2) as pool:
                    orders = [pool.submit(self.client.post, path, json=body) for _ in range(2)]
                    result, duplicate = [order.result(timeout=20) for order in orders]
                self.assertEqual(result.status_code,200,result.text[:300])
                self.assertEqual(duplicate.json(),result.json())
                self.assertEqual(self.client.post(path,json=body).json(),result.json())
                self.assertEqual(self.client.post(path,json=dict(body,requestId=str(uuid4()))).status_code,409)
            self.assertFalse(self.client.get(path).json()["offers"][1]["available"])
            history = self.client.get("/v1/world/season-points").json()
            self.assertEqual((history["balance"],len(history["purchases"])), (10,3))
            with connect() as db:
                self.assertEqual(db.execute("SELECT data FROM game.players WHERE id=%s",(pid,)).fetchone()["data"]["coins"],20)

    def check_world_tracking(self, pid):
        from psycopg.types.json import Jsonb
        from app.channel_jobs import database_time

        with connect() as db:
            row = db.execute("""SELECT id,data FROM game.channels WHERE id LIKE 'ow:sample:first:%'
                                AND jsonb_array_length(data->'monsters')>0 ORDER BY id LIMIT 1""").fetchone()
            world = row["data"]
            unit = world["monsters"][0]
            now = database_time(db)
            trace = dict(position=unit["position"], sequence=1, createdAt=now, expiresAt=now+180,
                         direction="row_negative", traceKind="grass", fixed=False, speciesId="field-rabbit", groupMinimum=2)
            unit["worldTracks"] = dict(monsterInstanceId=unit["monsterInstanceId"], traces=[trace], sequence=1)
            db.execute("UPDATE game.channels SET data=%s WHERE id=%s", (Jsonb(world), row["id"]))
            db.execute("UPDATE game.players SET channel=%s,data=data||%s WHERE id=%s",
                       (row["id"], Jsonb(dict(position=unit["position"])), pid))

        def current():
            return self.client.get("/v1/game/state").json()["me"]

        route = "/v1/world/tracks"
        me = current()
        start = me["fp"]
        for precise, costs, charge in ((False, (2,4), 2), (True, (0,2), 2), (True, (0,0), 0)):
            offer, = me["nearbyTracks"]
            self.assertNotIn("speciesId", offer)
            self.assertEqual((offer["quickCost"], offer["preciseCost"]), costs)
            body = dict(expectedVersion=me["version"], requestId=str(uuid4()),
                        trackId=offer["trackId"], precise=precise)
            response = self.client.post(route, json=body)
            self.assertEqual(response.status_code, 200, response.text[:300])
            receipt = response.json()["tracking"]
            self.assertEqual(receipt["fpCost"], charge)
            self.assertEqual("speciesId" in receipt, precise)
            self.assertNotIn("state", response.json())
            me = current()
            regions = me["worldGuild"]["regions"]
            self.assertEqual([r["mapId"] for r in regions], [world["mapDefinitionId"]] if precise else [])
            self.assertTrue(all(r["reportedAt"] is None for r in regions))
        self.assertEqual(me["fp"], start-4)
        self.assertTrue(any(entry["speciesId"] == receipt["speciesId"] and "observation" in entry["confirmed"]
                            for entry in me["worldGuild"]["research"]))
        with patch("app.application.world_entry.database_time", return_value=now+180):
            self.assertEqual(self.client.post(route, json=body).json(), response.json())
            fresh = dict(body, expectedVersion=me["version"], requestId=str(uuid4()))
            self.assertEqual(self.client.post(route, json=fresh).status_code, 409)
        with connect() as db:
            records = db.execute("""SELECT source_id FROM game.world_season_evidence
                                    WHERE player_id=%s AND goal='surveys'""", (pid,)).fetchall()
            self.assertEqual(records, [dict(source_id=world["mapDefinitionId"])])
            owner = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()
            self.assertEqual(owner["data"]["fp"], start-4)

        replacement = dict(trace, sequence=2)
        unit["worldTracks"].update(sequence=2, traces=[replacement], replacedTraces=[trace])
        with connect() as db:
            db.execute("UPDATE game.channels SET data=%s WHERE id=%s", (Jsonb(world), row["id"]))
        stale = self.client.post(route, json=dict(body, expectedVersion=me["version"], requestId=str(uuid4())))
        self.assertEqual(stale.status_code, 409)
        self.assertIn("같은 개체", stale.json()["messages"]["ko"])
        self.assertIn("No FP spent", stale.json()["messages"]["en"])
        after = current()
        self.assertEqual((after["fp"], after["version"]), (me["fp"], me["version"]))
        self.assertEqual(after["nearbyTracks"][0]["preciseCost"], 4)
        unit["worldTracks"].update(traces=[trace], replacedTraces=[])
        self.assertEqual(me["worldGuild"]["remainingDays"], 1)
        self.assertEqual(me["worldGuild"]["points"], 0)
        # 다음 주의 서로 다른 두 날짜에 새 흔적을 정밀 확인한다. 다른 활동 29점은 사전 조건이다.
        monday = me["worldSeason"]["startsAt"] + 7 * 86400
        with connect() as db:
            ledger = db.execute("SELECT data FROM game.players WHERE id=%s", (pid,)).fetchone()["data"]["worldGuildLedger"]
            ledger["awards"] = {str(n): dict(activity="report", earnedAt=now, points=1, sourceId=str(n))
                                for n in range(29)}
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s", (Jsonb(dict(worldGuildLedger=ledger)), pid))
        from app.postgres_game_inventory import catalog, refresh
        spec = catalog()["craft"]["survey-lens"]
        lenses = [str(uuid4()),str(uuid4())]
        with connect() as db:
            for number, iid in enumerate(lenses,1):
                db.execute("""INSERT INTO game.equipment_instances
                    (id,owner_player_id,definition_id,definition_version,definition_snapshot,current_durability,
                     max_durability,created_at,origin_contract_id,equipped_slot)
                    VALUES (%s,%s,'survey-lens',%s,%s,17,40,1,%s,%s)""",
                    (iid,pid,spec["version"],Jsonb(spec),str(uuid4()),f"accessory_{number}"))
            player = db.execute("SELECT id,data FROM game.players WHERE id=%s",(pid,)).fetchone()
            refresh(db,player)
            db.execute("UPDATE game.players SET data=%s WHERE id=%s",(Jsonb(player["data"]),pid))
        for sequence, earned in ((2, 0), (3, 1)):
            approved = monday + (sequence-2)*86400
            trace.update(sequence=sequence, createdAt=approved, expiresAt=approved+180)
            unit["worldTracks"]["sequence"] = sequence
            with connect() as db:
                db.execute("UPDATE game.channels SET data=%s WHERE id=%s", (Jsonb(world), row["id"]))
            with patch("app.channel_jobs.database_time", return_value=approved), patch(
                    "app.application.world_entry.database_time", return_value=approved):
                me = current()
                command = dict(expectedVersion=me["version"], requestId=str(uuid4()),
                               trackId=me["nearbyTracks"][0]["trackId"], precise=True)
                if sequence == 2:
                    self.assertEqual([item["instanceId"] for item in me["nearbyTracks"][0]["surveyLenses"]],lenses)
                    command.update(toolInstanceId=lenses[1])
                    for changes in (dict(precise=False),dict(toolInstanceId=str(uuid4()))):
                        self.assertEqual(self.client.post(route,json=dict(command,**changes)).status_code,409)
                result = self.client.post(route, json=command)
                self.assertEqual(result.status_code, 200, result.text[:300])
                if sequence == 2:
                    self.assertEqual(result.json()["tracking"]["toolInstanceId"],lenses[1])
                    latest = current()
                    self.assertNotIn("surveyLenses",latest["nearbyTracks"][0])
                    repeat = dict(command,requestId=str(uuid4()),expectedVersion=latest["version"],toolInstanceId=lenses[0])
                    self.assertEqual(self.client.post(route,json=repeat).status_code,409)
                self.assertEqual(result.json()["tracking"]["guildPointsEarned"], earned)
                self.assertEqual(self.client.post(route, json=command).json(), result.json())
                self.assertEqual(current()["worldGuild"]["points"], 29+earned)
        with connect() as db:
            evidence = db.execute("""SELECT source_id FROM game.world_season_evidence
                                     WHERE player_id=%s AND goal='guild'""", (pid,)).fetchall()
            self.assertEqual(evidence, [dict(source_id=pid)])
            uses = db.execute("SELECT instance_id FROM game.world_tool_use WHERE player_id=%s",(pid,)).fetchall()
            self.assertEqual(uses,[dict(instance_id=lenses[1])])

    def check_world_extension(self, player_id, fields):
        from app import world_fields
        from psycopg.types.json import Jsonb

        clearing, ridge, terrace = world_fields.MOSS_CLEARING, world_fields.RIDGE, world_fields.TERRACE
        nodes = {m["id"]: m for m in self.client.get("/v2/maps/world").json()["maps"]}
        self.assertEqual((nodes[ridge]["column"], nodes[ridge]["row"]), (-2, -2))
        self.assertEqual((nodes[terrace]["column"], nodes[terrace]["row"]), (-3, -2))
        self.assertNotIn((31, 15), fields[ridge]["cells"])
        self.assertNotIn(ridge, [g["target"] for g in fields[clearing]["connections"]])
        with connect() as db:
            db.execute("UPDATE game.players SET channel=%s,data=data || %s WHERE id=%s",
                       ("ow:sample:first:" + clearing, Jsonb(dict(position=dict(column=0, row=16))), player_id))
        route = self.client.get("/v1/maps/route", params=dict(destination=terrace))
        self.assertEqual(route.status_code, 200, route.text[:300])
        option = route.json()["options"][0]
        self.assertEqual(option["maps"], [ridge, terrace])
        self.assertIsNone(option["protected"])
        self.assertIn(clearing, option["economy"]["exposedMaps"])
        for name, cell in ((clearing, (0, 16)), (ridge, (31, 15))):
            variant = fields[name][world_fields.VARIANT]
            self.assertNotIn(cell, variant["spawn_cells"])
            self.assertNotIn(cell, variant["large_spawn_cells"])
            self.assertIn(cell, variant["cells"])
        self.assertIn((31, 15), fields[ridge][world_fields.VARIANT]["road_buffer"])
        before = self.client.get("/v1/game/state").json()["me"]
        choice = dict(requestId=str(uuid4()), expectedVersion=before["version"], mapId=ridge,
                      expectedRevision=before["worldDestination"]["revision"])
        selected = self.client.post("/v1/maps/destination", json=choice)
        self.assertEqual(selected.status_code, 200, selected.text[:300])
        self.assertEqual(selected.json()["state"]["me"]["worldDestination"]["mapId"], ridge)
        for destination, x, y in ((ridge, 31, 15), (clearing, 0, 16)):
            current = self.client.get("/v1/maps/current").json()
            gate = next(g for g in current["connections"] if g["target"] == destination)
            player = self.client.get("/v1/game/state").json()["me"]
            command = dict(requestId=str(uuid4()), expectedVersion=player["version"], connectionId=gate["id"])
            expected_channel = "ow:sample:first:" + destination
            if destination == ridge:
                expected_channel = self.check_gate_channels(player, command, expected_channel, ridge)
                command["destinationChannelId"] = expected_channel
            response = self.client.post("/v1/maps/transitions", json=command)
            self.assertEqual(response.status_code, 200, response.text[:300])
            state = response.json()["state"]
            self.assertEqual(state["channel"]["id"], expected_channel)
            arrival_revision = choice["expectedRevision"] + (2 if destination == ridge else 4)
            self.assertEqual(state["me"]["worldDestination"], dict(mapId=None, revision=arrival_revision))
            if destination == ridge:
                # 반대편으로 돌아갈 목적지를 지정한 뒤 직전 도착 영수증을 재요청한다.
                next_choice = dict(requestId=str(uuid4()), expectedVersion=state["me"]["version"],
                                   mapId=clearing, expectedRevision=arrival_revision)
                updated = self.client.post("/v1/maps/destination", json=next_choice)
                self.assertEqual(updated.status_code, 200, updated.text[:300])
                committed = updated.json()["state"]["me"]
                self.assertEqual(committed["worldDestination"], dict(mapId=clearing, revision=arrival_revision+1))
                self.assertEqual(self.client.post("/v1/maps/transitions", json=command).json(), response.json())
                latest = self.client.get("/v1/game/state").json()["me"]
                for key in ("version", "worldDestination", "position", "fp"):
                    self.assertEqual(latest[key], committed[key])
                changed = dict(command, destinationChannelId="ow:sample:first:" + destination)
                self.assertEqual(self.client.post("/v1/maps/transitions", json=changed).status_code, 409)
            self.assertEqual(state["me"]["position"], dict(column=x, row=y))
            if destination == ridge:
                view = state["map"]
                self.assertEqual(view["terrainCodes"][view["terrainRows"][y][x]], "dirt-road")
                self.assertNotIn(state["me"]["position"], view["blocked"])

    def check_gate_channels(self, player, command, default, destination):
        path = "/v1/maps/transitions"
        alternative = default + "-second"
        with connect() as db:
            db.execute("INSERT INTO game.channels(id,data) SELECT %s,data FROM game.channels WHERE id=%s",
                       (alternative, default))
            db.execute("INSERT INTO game.channel_directory(channel_id,map_definition_id,address) VALUES (%s,%s,'gate22')",
                       (alternative, destination))
            db.execute("""UPDATE game.channels SET data=data||'{"status":"CLOSED"}' WHERE id=%s""", (default,))
        listed = self.client.get("/v1/channels").json()
        self.assertIn(alternative, [row["id"] for row in listed if row["status"] == "OPEN"])
        for channel in (None, destination, "ow:sample:other:"+destination, "ow:sample:first:iseulon"):
            body = dict(command, destinationChannelId=channel) if channel else command
            blocked = self.client.post(path, json=body)
            self.assertEqual(blocked.status_code, 409, blocked.text[:300])
        with patch("app.postgres_game_population.CAPACITY", 0):
            refused = self.client.post(path, json=dict(command, destinationChannelId=alternative))
            self.assertEqual(refused.json()["code"], "CHANNEL_FULL")
        after = self.client.get("/v1/game/state").json()["me"]
        for key in ("version","position","fp","worldDestination"):
            self.assertEqual(after[key], player[key])
        return alternative

    def test_delete_world_character(self):
        target = self.legacy_player()
        url = "/v2/players/me/story-characters"
        with connect() as db:
            db.execute("UPDATE game.cognito_players SET open_world_player_id=%s WHERE player_id=%s",
                       (target,self.player))
            db.execute("UPDATE game.story_characters SET season_id='@world',selected=true WHERE player_id=%s",(target,))
            db.execute("""UPDATE game.players SET data=data ||
                '{"openWorldOnly":true,"fpSourceSeason":"first","fp":32}'::jsonb WHERE id=%s""",(target,))
        generation = self.client.get(url).json()["generation"]
        body = dict(fromPlayerId=target,generation=generation,characterId=target,confirmation="second")
        delete = url+"/open-world/delete"
        for invalid in (dict(characterId=self.player),dict(confirmation="first"),dict(generation=generation+1)):
            self.assertEqual(self.client.post(delete,json=dict(body,**invalid)).status_code,409)
        contract, loan = str(uuid4()), str(uuid4())
        with connect() as db:
            db.execute("""INSERT INTO game.refining_contracts
                (id,owner_player_id,facility_id,request_id,quote,started_at,ready_at)
                VALUES (%s,%s,'sample',%s,'{}',1,2)""", (contract, target, contract))
        blocked = self.client.post(delete, json=body)
        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertIn("WORLD_WORKSHOP_PENDING", blocked.text)
        self.assertEqual(self.client.get(url).json()["playerId"], target)
        with connect() as db:
            db.execute("UPDATE game.refining_contracts SET claimed_at=3 WHERE id=%s", (contract,))
            db.execute("""INSERT INTO game.player_loans
                (id,source_player_id,borrower_account_id,request_id,snapshot,started_at,expires_at,health_state)
                VALUES (%s,%s,%s,%s,'{}',1,2,'{"battleId":"unfinished"}')""",
                (loan, target, self.player, loan))
        self.assertEqual(self.client.post(delete, json=body).status_code, 409)
        self.assertEqual(self.client.get(url).json()["generation"], generation)
        with connect() as db:
            db.execute("UPDATE game.player_loans SET health_state='{}' WHERE id=%s", (loan,))
        gear = str(uuid4())
        with connect() as db:
            db.execute("""INSERT INTO game.equipment_instances
                (id,owner_player_id,definition_id,definition_version,definition_snapshot,current_durability,
                 max_durability,created_at,origin_contract_id,reservation_id)
                 VALUES (%s,%s,'sample',1,'{}',1,1,1,%s,%s)""", (gear,target,gear,contract))
        for reason in ("reservation", "battle"):
            blocked = self.client.post(delete, json=body)
            self.assertEqual(blocked.status_code, 409, reason)
            self.assertEqual(blocked.json()["code"], "WORLD_SETTLEMENT_PENDING")
            self.assertEqual(self.client.get(url).json()["generation"], generation)
            with connect() as db:
                if reason == "reservation":
                    db.execute("UPDATE game.equipment_instances SET reservation_id=NULL WHERE id=%s", (gear,))
                    db.execute("""UPDATE game.players SET data=data||'{"worldBattleHold":{"reason":"sample"}}'
                                  WHERE id=%s""", (target,))
                else:
                    db.execute("UPDATE game.players SET data=data-'worldBattleHold' WHERE id=%s", (target,))
        result = self.client.post(delete,json=body)
        self.assertEqual(result.json(),dict(user_id=self.player,generation=generation+1))
        self.assertEqual(len(self.client.get(url).json()["characters"]),1)
        with connect() as db:
            self.assertEqual(db.execute("SELECT data FROM game.players WHERE id=%s",(self.player,)).fetchone()["data"]["fp"],32)
            self.assertIn("deletedAt",db.execute("SELECT data FROM game.players WHERE id=%s",(target,)).fetchone()["data"])

    def test_account_points_keep_debt_and_latest_login_when_combining_old_records(self):
        from psycopg.types.json import Jsonb
        from app.application.world_entry import daily_points

        other = self.legacy_player()
        now = 1800000000
        debt = dict(fp=-1, fpFractionHundredths=75, fpPrecisionPolicyVersion=2,
                    fpUpdatedAt=now, fpLoginDate="2027-01-14")
        with connect() as db:
            old = dict(fp=990, fpUpdatedAt=now, fpLoginDate="2027-01-15")
            for pid, points in [(self.player, debt), (other, old)]:
                db.execute("UPDATE game.players SET data=data || %s WHERE id=%s", (Jsonb(points), pid))
        for _ in range(2):
            self.assertEqual(self.client.get("/v2/players/me/story-characters").status_code, 200)
        with connect() as db:
            data = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
        self.assertEqual(data["fpLoginDate"], old["fpLoginDate"])
        daily_points(data, now)
        self.assertEqual((data["fp"], data["fpFractionHundredths"], data["fpUpdatedAt"]), (-1, 75, now))

    def test_zz_account_points_follow_story_and_world(self):
        from psycopg.types.json import Jsonb
        from app.map_asset_source import MAP_ASSET_ROOT_DIRECTORY
        from app.postgres_game_field import can_step
        from app.postgres_game_world import initialize, load_worlds

        if not MAP_ASSET_ROOT_DIRECTORY.is_dir():
            self.skipTest("공개 맵 에셋이 설치되지 않았습니다.")
        fields = {}
        worlds = load_worlds(fields)
        self.client.app.state.fields = fields
        with connect() as db:
            initialize(db, worlds)
        url = "/v2/players/me/story-characters"

        def command(path, version, **kwargs):
            body = dict(requestId=str(uuid4()), expectedVersion=version, **kwargs)
            response = self.client.post(path, json=body)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(self.client.post(path, json=body).json(), response.json())
            return response.json()["state"]["me"]

        first = command("/v2/players/me", 0, nickname="계정")
        self.assertEqual(first["fp"], 400)
        other, world = str(uuid4()), str(uuid4())
        with connect() as db:
            from types import SimpleNamespace
            from app.application.world_entry import create

            for pid, season in [(other, "second"), (world, "@world")]:
                creation = SimpleNamespace(nickname=season, expectedVersion=0)
                child = create(db, pid, creation, fields, channel_jobs.database_time(db), account_primary=False)
                self.assertNotIn("fp", child["data"])
                extras = dict(achievementSeasonId=season, fp=990, openWorldOnly=pid == world, version=1)
                db.execute("UPDATE game.players SET data=data || %s WHERE id=%s", (Jsonb(extras), pid))
                db.execute("INSERT INTO game.story_characters(owner_id,season_id,player_id) VALUES (%s,%s,%s)",
                           (self.player, season, pid))
            db.execute("UPDATE game.cognito_players SET open_world_player_id=%s WHERE player_id=%s",
                       (world, self.player))
        generation = self.client.get(url).json()["generation"]
        selected = self.client.post(url, json=dict(fromPlayerId=self.player, generation=generation,
                                                    seasonId="second", mode="SEASON"))
        self.assertEqual(selected.json()["user_id"], other)
        me = command("/v1/world/enter", 1)
        self.assertEqual(me["fp"], 400)
        field = fields["meadow"]
        step = next(dict(column=x, row=y) for x,y in sorted(field["cells"])
                    if can_step(field, me["position"], dict(column=x,row=y)))
        # 영수증 저장 실패까지는 이동과 계정 차감이 모두 미확정이다.
        move = dict(requestId=str(uuid4()), expectedVersion=2, position=step)
        def submit_move():
            return self.client.post("/v1/game/moves", json=move)

        with patch("app.application.field_move.record_command", side_effect=RuntimeError("rollback")):
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                submit_move()
        after_failure = self.client.get("/v1/game/state").json()["me"]
        self.assertEqual((after_failure["fp"], after_failure["position"]), (400, me["position"]))
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = [pool.submit(submit_move) for _ in range(2)]
            responses = [future.result() for future in pending]
        self.assertEqual([res.status_code for res in responses], [200, 200])
        self.assertEqual(responses[0].json(), responses[1].json())
        moved = responses[0].json()["state"]["me"]
        self.assertLess(moved["fp"], 400)
        with connect() as db:
            db.execute("UPDATE game.story_characters SET selected=false WHERE player_id=%s", (other,))
            db.execute("UPDATE game.story_characters SET selected=true WHERE player_id=%s", (world,))
            data = db.execute("SELECT data FROM game.players WHERE id=%s", (other,)).fetchone()["data"]
            self.assertNotIn("fp", data)
            self.assertEqual(data["legacyCharacterFieldPoints"]["fp"], 990)
        self.assertEqual(self.client.get("/v1/game/state").json()["me"]["fp"], moved["fp"])
        self.assertEqual(self.client.get("/v1/game/substitute-hunts/catalog").json()["fp"], moved["fp"])
        result = self.client.post(url+"/open-world/delete", json=dict(fromPlayerId=world,
            generation=selected.json()["generation"], characterId=world, confirmation="@world"))
        self.assertEqual(result.json()["user_id"], self.player)
        self.assertEqual(self.client.get("/v1/game/state").json()["me"]["fp"], moved["fp"])

    def test_existing_selection(self):
        other = self.legacy_player()
        url = "/v2/players/me/story-characters"
        roster = self.client.get(url).json()
        body = dict(fromPlayerId=self.player, generation=roster["generation"], seasonId="unknown", mode="SEASON")
        self.assertEqual(self.client.post(url, json=body).status_code, 409)
        body["seasonId"] = "second"
        result = self.client.post(url, json=body).json()
        self.assertEqual(result["user_id"], other)
        self.assertEqual(self.client.post(url, json=body).status_code, 409)
        self.login()
        self.assertEqual(self.client.get("/v1/auth/me").json()["user_id"], other)
        self.assertEqual(self.client.get("/v2/players/me").json()["nickname"], "second")
        self.assertEqual(self.client.get("/v1/community/world").status_code, 403)

    def test_save_review_freezes_revision(self):
        self.legacy_player()
        url = "/v2/players/me/save-slots/manual1"
        with ThreadPoolExecutor(2) as pool:
            statuses = list(pool.map(lambda _: self.client.put(url, json={"expectedRevision": None}).status_code, range(2)))
        self.assertEqual(sorted(statuses), [200, 409])
        slots = self.client.get("/v1/game/save-slots").json()
        self.assertNotIn("hidden", str(slots))
        revision = dict(expectedRevision=slots["slots"][0]["revision"])
        review = url + "/restore-requests"
        self.assertEqual(self.client.post(review, json=revision).status_code, 200)
        with connect() as db:
            db.execute("""UPDATE game.players SET data=jsonb_set(data,'{coins}','42') WHERE id=%s""", (self.player,))
        self.assertEqual(self.client.put(url, json=revision).status_code, 200)
        self.assertEqual(self.client.put(url, json=revision).status_code, 409)
        self.assertEqual(self.client.post(review, json=revision).status_code, 200)
        with connect() as db:
            rows = db.execute("SELECT payload,status FROM game.player_restore_requests WHERE owner_id=%s",
                              (self.player,)).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["status"], "PENDING")
            self.assertEqual(rows[0]["payload"]["player"]["coins"], 21)

    def test_world_save_season_isolation(self):
        from app.application import costumes, save_slots
        from app.rule_errors import RuleError
        from app.domain import world_season

        self.world_guild_fixture()
        url = "/v2/players/me/save-slots"
        slot = url + "/manual1"
        review = slot + "/restore-requests"
        empty = dict(expectedRevision=None)
        self.assertEqual(self.client.put(slot, json=empty).status_code, 200)
        revision = self.client.get(url).json()["slots"][0]["revision"]
        old = dict(expectedRevision=revision)
        self.assertEqual(self.client.post(review, json=old).status_code, 200)
        series = costumes.policy()[0]
        with connect() as db:
            db.execute("UPDATE game.player_restore_requests SET status='APPROVED' WHERE owner_id=%s", (self.player,))
            payload = save_slots.lock_approved_restore_payload(db, self.player, revision)
            self.assertEqual(payload["player"]["worldSeasonId"], "first")
            db.execute("""UPDATE game.players SET channel='ow:sample:second:iseulon',
                       data=data||'{"worldSeasonId":"second"}'::jsonb WHERE id=%s""", (self.player,))
        series.update(worldSeasonId="second")
        current = self.client.get(url).json()
        self.assertEqual(current["slots"], [])
        self.assertEqual(current["requests"], [])
        self.assertEqual(self.client.post(review, json=old).status_code, 409)
        with connect() as db, self.assertRaises(RuleError):
            save_slots.lock_approved_restore_payload(db, self.player, revision)
        self.assertEqual(self.client.put(slot, json=old).status_code, 409)
        self.assertEqual(self.client.put(slot, json=empty).status_code, 200)
        self.assertNotEqual(self.client.get(url).json()["slots"][0]["revision"], revision)
        with patch.object(save_slots, "database_time", return_value=world_season.schedule(series)["endsAt"]):
            self.assertEqual(self.client.get(url).status_code, 409)

    def test_save_isolation(self):
        other = self.legacy_player()
        url = "/v1/game/save-slots"
        body = {"expectedRevision": None}
        self.assertEqual(self.client.put(url+"/manual1", json=body).status_code, 200)
        revision = self.client.get(url).json()["slots"][0]["revision"]
        with connect() as db:
            db.execute("UPDATE game.story_characters SET selected=true WHERE player_id=%s", (other,))
        self.assertEqual(self.client.get(url).json()["slots"], [])
        self.assertEqual(self.client.post(url+"/manual1/restore-requests",
                                         json={"expectedRevision": revision}).status_code, 409)
        with connect() as db:
            db.execute("UPDATE game.story_characters SET selected=false WHERE player_id=%s", (other,))
            db.execute("""UPDATE game.players SET data=jsonb_set(data,'{achievementSeasonId}','"third"')
                          WHERE id=%s""", (self.player,))
        self.assertEqual(self.client.put(url+"/manual1", json=body).status_code, 409)
        with connect() as db:
            self.assertEqual(str(db.execute("SELECT revision FROM game.player_save_slots WHERE owner_id=%s",
                                           (self.player,)).fetchone()["revision"]), revision)

    def test_stream_retention(self):
        from app.postgres_worker import prune_stream
        with connect() as db:
            db.execute("INSERT INTO game.players(id,data,epoch) VALUES (%s,'{}',3)",(self.player,))
            now = channel_jobs.database_time(db)
            db.execute("INSERT INTO game.tickets VALUES (%s,%s,1,0)",(self.player,self.player))
            for epoch,seq,age in [(2,1,900),(3,1,700),(3,2,100),(3,3,800)]:
                db.execute("INSERT INTO game.events(player,epoch,seq,created,payload) VALUES (%s,%s,%s,%s,'{}')",
                           (self.player,epoch,seq,now-age))
        with worker_connection() as db, db.transaction():
            self.assertGreaterEqual(prune_stream(db),2)
        with connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM game.tickets WHERE hash=%s",(self.player,)).fetchone())
            rows = db.execute("SELECT seq FROM game.events WHERE player=%s ORDER BY seq",(self.player,)).fetchall()
            self.assertEqual([r["seq"] for r in rows],[2,3])
            rows = db.execute("SELECT epoch,min_retained_sequence FROM game.event_retention WHERE player=%s",
                              (self.player,)).fetchall()
            self.assertEqual(rows,[dict(epoch=3,min_retained_sequence=2)])

    def test_channel_population(self):
        from app import postgres_game_population as population
        from app.postgres_game_world import initialize
        from psycopg.types.json import Jsonb
        channel = uuid4().hex
        with connect() as db, patch.object(population,"CAPACITY",3), patch.object(population,"MAX_MULTIPLIER",3):
            initialize(db,{channel:dict(mapDefinitionId=channel,version=0,status="OPEN",monsters=[])})
            for seen,activity,battle in [(999,999,None),(990,990,None),(999,700,None),(900,900,"pending")]:
                db.execute("INSERT INTO game.players(id,channel,seen,data) VALUES (%s,%s,%s,%s)",
                           (uuid4().hex,channel,seen,Jsonb(dict(mode="FIELD",lastUserActivityAt=activity,battleId=battle))))
            counts = population.channels(db,1000,channel)[0]
            self.assertEqual((counts["onlineUsers"],counts["reservedSeats"]),(2,3))
            self.assertEqual(population.respawn_delay(db,channel,60,1000),30)
            self.assertEqual(population.respawn_delay(db,channel,60,1040),60)
            from app.rule_errors import RuleError
            with self.assertRaises(RuleError):
                population.check_seat(db,channel,1000)
            population.check_seat(db,channel,1040)

    def test_channel_initialization(self):
        from app.postgres_game_world import initialize
        self.legacy_player()
        name = "test-" + uuid4().hex
        worlds = {name: dict(mapDefinitionId=name, version=0, status="OPEN", monsters=[
            dict(id="sample", state="AVAILABLE", monsterInstanceId="hidden", movement=dict(mode="ROAM", turn=1)),
            dict(id="other", state="COOLDOWN")])}
        with connect() as db:
            db.execute("""UPDATE game.players SET channel=%s,data=jsonb_set(data,'{mode}','"FIELD"')
                          WHERE id=%s""", (name, self.player))
        url = "/v1/game/state"
        self.assertEqual(self.client.get(url).status_code, 409)

        def seed(_):
            with connect() as db:
                return initialize(db, worlds)

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(seed, range(2))), [0, 1])
        state = self.client.get(url).json()
        self.assertEqual(state["channel"]["id"], name)
        self.assertEqual(state["monsters"], [dict(id="sample", state="AVAILABLE", movement=dict(mode="ROAM"))])
        self.assertNotIn("hidden", str(state))
        worlds[name]["monsters"] = []
        self.assertEqual(seed(None), 0)
        unchanged = self.client.get(url).json()
        self.assertGreaterEqual(unchanged.pop("serverTime"), state.pop("serverTime"))
        self.assertEqual(unchanged, state)
        with connect() as db:
            db.execute("UPDATE game.channels SET data='{}' WHERE id=%s", (name,))
            with self.assertRaises(ValueError):
                initialize(db, {"aaa": dict(mapDefinitionId="aaa", monsters=[]), **worlds})
            self.assertIsNone(db.execute("SELECT 1 FROM game.channels WHERE id='aaa'").fetchone())

    def test_zz_entry_to_world(self):
        from app.domain.story_regions import TRACE_MAPS
        from app.postgres_game_entry import garam_visit_maps
        from psycopg.types.json import Jsonb
        from app.postgres_game_field import can_step
        from app.postgres_game_world import load_worlds, initialize
        from app.map_asset_source import MAP_ASSET_ROOT_DIRECTORY
        if not MAP_ASSET_ROOT_DIRECTORY.is_dir():
            self.skipTest("공개 맵 에셋이 설치되지 않았습니다.")
        fields={}
        worlds=load_worlds(fields)
        self.client.app.state.fields=fields
        with connect() as db:
            initialize(db,worlds)
        state=lambda:self.client.get("/v1/game/state").json()
        def cmd(url,version,**extra):
            body=dict(requestId=str(uuid4()),expectedVersion=version,**extra)
            res=self.client.post(url,json=body)
            self.assertEqual(res.status_code,200,res.text)
            self.assertEqual(self.client.post(url,json=body).json(),res.json())
            return res.json()
        cmd("/v2/players/me",0,nickname="  초행자 ")
        # 연출 전용 배경과 다른 스토리의 전용 지역은 방문지 목록에 나오지 않는다.
        destinations = (set(fields) & garam_visit_maps()) - TRACE_MAPS
        self.assertIn("meadow", destinations)
        for version in (1, 2):
            catalog = self.client.get(f"/v{version}/maps/world").json()
            self.assertEqual(catalog["version"],version+1)
            self.assertEqual({item["id"] for item in catalog["maps"]}, destinations)
            for node in catalog["maps"]:
                self.assertTrue({gate["target"] for gate in node["connections"]} <= destinations)
        self.assertEqual(self.client.get("/v2/players/me/hunts").json()["entries"],[])
        self.assertEqual(state()["me"]["nickname"],"초행자")
        self.assertEqual(state()["me"]["mode"],"LOBBY")
        self.assertEqual(self.client.post("/v2/players/me",json=dict(requestId=str(uuid4()),
                         expectedVersion=0,nickname="다시")).status_code,409)
        cmd("/v1/world/enter",1)
        me=state()["me"]
        self.assertNotIn("firstAid", me)
        self.assertEqual((me["hp"],me["fp"],me["cp"],me["mode"]),(10,400,0,"FIELD"))
        self.assertEqual(me["costumeAppearance"]["costumeId"], "default")
        self.assertEqual(me["battleSkillLoadout"],[])
        self.assertEqual(me["skills"],dict(physical_activity=1, literacy=1))
        pos=me["position"]
        field=fields["meadow"]
        step=next(dict(column=x,row=y) for x,y in sorted(field["cells"])
                  if can_step(field,pos,dict(column=x,row=y)))
        cmd("/v1/game/moves",2,position=step)
        cmd("/v1/world/away",3)
        cmd("/v1/world/resume",4)
        self.assertEqual(self.client.post("/v1/sessions/activity",json={}).status_code,200)
        self.assertEqual(self.client.post("/v1/sessions/heartbeat").status_code,200)
        self.login()
        self.assertEqual(state()["me"]["position"],step)
        self.assertTrue(any(c["mapDefinitionId"]=="meadow" for c in self.client.get("/v1/channels").json()))
        with connect() as db:
            row=db.execute("SELECT data FROM game.players WHERE id=%s",(self.player,)).fetchone()["data"]
            self.assertEqual(row["equipmentLoadout"]["slots"]["body"]["definitionId"], "training-armor")
            self.assertNotIn("main_hand", row["equipmentLoadout"]["slots"])
            from app.story_first_hunt import equip_training_sword, teach, CUT
            from app.rule_errors import RuleError
            player = dict(id=self.player, data=row)
            with self.assertRaisesRegex(RuleError, "길바람"):
                equip_training_sword(db, player, uuid4(), 1)
            teach(row, CUT)
            equip_training_sword(db, player, uuid4(), 1)
            equip_training_sword(db, player, uuid4(), 1)
            self.assertEqual(row["equipmentLoadout"]["slots"]["main_hand"]["definitionId"],"training-longsword")
            # 아래 성장·슬롯 명령은 첫 수업과 보상을 받은 상태에서 검사한다.
            row.update(cp=1, cpGeneral=1)
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(row), self.player))
            self.assertEqual(row["citizenships"][0]["playerId"],self.player)
            # 갑옷은 지급과 동시에 착용하고 검은 수업 후 장착한다. 재시도해도 장착 이력은 한 건이다.
            events = db.execute(
                """SELECT item.definition_id, event.event_kind FROM game.equipment_history AS event
                   JOIN game.equipment_instances AS item ON item.id=event.instance_id
                   WHERE event.owner_player_id=%s""", (self.player,)
            ).fetchall()
            self.assertCountEqual(
                [(event["definition_id"], event["event_kind"]) for event in events],
                [("training-armor", "ACQUIRED"), ("training-longsword", "ACQUIRED"),
                 ("training-longsword", "EQUIPPED")],
            )

        cmd("/v1/game/rest/start",5)
        resting = state()["me"]["fieldRest"]
        self.assertTrue(resting["active"])
        cmd("/v2/players/me/attributes",6,attribute="body")
        self.assertEqual(state()["me"]["cp"],0)
        self.assertEqual(state()["me"]["attributes"]["body"],2)
        url="/v2/players/me/skills"
        body=dict(requestId=str(uuid4()),expectedVersion=7,skill="literacy")
        self.assertEqual(self.client.post(url,json=body).status_code,409)
        with connect() as db:
            db.execute("""UPDATE game.players SET data=jsonb_set(data,'{sp}','1') WHERE id=%s""",(self.player,))
        cmd(url,7,skill="literacy")
        self.assertEqual(state()["me"]["skills"]["literacy"],2)
        after_growth = state()["me"]
        self.assertIn("literacy", after_growth["skillDefinitions"])
        for key in ("active", "startedAt", "nextRecoveryAt"):
            self.assertEqual(after_growth["fieldRest"][key], resting[key])
        self.assertEqual(state()["me"]["sp"],0)
        cmd("/v2/players/me/skill-loadout",8,skills=["longsword_technique"])
        cmd("/v2/players/me/automatic-pattern",9,pattern=None)
        self.assertEqual(self.client.get("/v2/players/me/automatic-pattern").json(),
                         dict(playerVersion=10,pattern=None))

        self.assertTrue(state()["me"]["fieldRest"]["active"])
        with connect() as db:
            data=db.execute("SELECT data FROM game.players WHERE id=%s",(self.player,)).fetchone()["data"]
            data["fieldRestSettledAt"] -= 62
            data["fieldRestStartedAt"] -= 62
            data.update(hp=1,healthRecoveryPending=True,consumables={"clean-bandage":1})
            data["skills"]["first_aid"]=1
            db.execute("UPDATE game.players SET data=%s WHERE id=%s",(Jsonb(data),self.player))
        cmd("/v1/game/rest/stop",10)
        hp=state()["me"]["hp"]
        self.assertIn(hp,(3,5))
        with connect() as db:
            db.execute("UPDATE game.players SET data=jsonb_set(data,'{position}',%s) WHERE id=%s",
                       (Jsonb(field["spawn"]["startPoint"]),self.player))
        denied = self.client.post("/v1/game/skills/first-aid",json=dict(requestId=str(uuid4()),expectedVersion=11))
        self.assertEqual(denied.json()["code"],"SKILL_SAFE_ZONE")
        with connect() as db:
            db.execute("""UPDATE game.players SET data=jsonb_set(data,'{position}',
                (SELECT data->'monsters'->0->'position' FROM game.channels WHERE id='meadow')) WHERE id=%s""",
                (self.player,))
        cmd("/v1/game/skills/first-aid",11)
        self.assertEqual(state()["me"]["hp"],hp+5)
        self.assertFalse(state()["me"]["healthRecoveryPending"])
        self.assertEqual(self.client.post("/v1/game/skills/first-aid",
            json=dict(requestId=str(uuid4()),expectedVersion=12)).status_code,409)

        with connect() as db:
            target=db.execute("SELECT data->'monsters'->0 AS m FROM game.channels WHERE id='meadow'").fetchone()["m"]
            data=db.execute("SELECT data FROM game.players WHERE id=%s",(self.player,)).fetchone()["data"]
            data["skills"].update(scouting=1,mineral_exploration=1,treasure_exploration=1)
            data["position"]=target["position"]
            db.execute("UPDATE game.players SET data=%s WHERE id=%s",(Jsonb(data),self.player))
        fp=state()["me"]["fp"]
        with patch("app.postgres_game_observation.randbelow",side_effect=[99,0,0,99]) as draw:
            def attempt(version):
                return cmd("/v1/game/skills/scout",version,monsterId=target["id"])["scouting"]
            self.assertNotIn("countBand",attempt(12))
            self.assertIn("riskGrade",attempt(13))
            url="/v1/game/skills/explore"
            args=dict(position=target["position"],resourceKind="mineral")
            self.assertEqual(cmd(url,14,**args)["exploration"]["reward"]["itemId"],"iron-ore")
            self.assertEqual(self.client.post(url,json=dict(requestId=str(uuid4()),expectedVersion=15,**args)).status_code,409)
            args["resourceKind"]="treasure"
            self.assertFalse(cmd(url,15,**args)["exploration"]["succeeded"])
            self.assertEqual(draw.call_count,4)
        self.assertEqual(state()["me"]["fp"],fp-6)
        with connect() as db:
            db.execute("UPDATE game.players SET seen=seen-200 WHERE id=%s",(self.player,))
        cmd("/v1/game/rest/start",16)
        with connect() as db:
            db.execute("""UPDATE game.players SET seen=seen-200,
                data=jsonb_set(data,'{fieldRestSettledAt}',to_jsonb(seen-200)) WHERE id=%s""",(self.player,))
        self.client.post("/v1/sessions/heartbeat").raise_for_status()
        self.assertFalse(state()["me"]["fieldRest"]["active"])
        self.assertEqual(state()["me"]["hp"],hp+5)

    def test_zz_city_workshop_missing_format(self):
        self.check_city_workshop(legacy=True)

    def test_zz_city_workshop(self):
        self.check_city_workshop(legacy=False)

    def check_city_workshop(self, legacy):
        from app.postgres_game_world import initialize
        from psycopg.types.json import Jsonb
        shop = "/v1/game/workshops/iseulon-workshop/"
        entrance = dict(column=27,row=25)
        self.client.app.state.fields = dict(iseulon=dict(facilities=[dict(facilityId="iseulon-workshop", entrance=entrance)]))
        with connect() as db:
            initialize(db,dict(iseulon=dict(mapDefinitionId="iseulon",version=0,status="OPEN",monsters=[])))
            data = dict(mode="FIELD",name="artisan",achievementSeasonId="initial",version=0,coins=100,
                        attributes=dict(body=1),hp=10,materials=dict(hide=6),position=dict(column=1,row=1))
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,'iseulon',%s)",(self.player,Jsonb(data)))
        self.assertEqual(self.client.get(shop+"refining-catalog").status_code,409)
        with connect() as db:
            data["position"]=entrance
            db.execute("UPDATE game.players SET data=%s WHERE id=%s",(Jsonb(data),self.player))
        self.assertEqual(self.client.get(shop+"refining-catalog").json()["grades"],["low"])
        quote=shop+"refining-quote?collectionId=hide&quantity=2&grade="
        self.assertEqual(self.client.get(quote+"high").status_code,409)
        q=self.client.get(quote+"low").json()
        body=dict(requestId=str(uuid4()),expectedVersion=0,quoteToken=q["quoteToken"],collectionId="hide",quantity=2,grade="low")
        url=shop+"refining-contracts"
        self.assertEqual(self.client.post(url,json=dict(body,quantity=1)).status_code,409)
        r=self.client.post(url,json=body)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.client.post(url,json=body).json(),r.json())
        cid=r.json()["receipt"]["contractId"]
        result="/v1/game/refining-results/"+body["requestId"]
        self.assertEqual(self.client.get(result).json()["contractId"],cid)
        self.assertEqual(self.client.get(url).json()["entries"][0]["status"],"IN_PROGRESS")
        self.assertEqual(self.client.get(url+"?after="+cid).json()["entries"],[])
        claim=url+"/"+cid+"/claim"
        self.assertEqual(self.client.post(claim,json=dict(expectedVersion=1)).status_code,409)
        if legacy:
            with connect() as db:
                db.execute("UPDATE game.refining_contracts SET quote=quote-'outputMaterial' WHERE id=%s", (cid,))
            page = self.client.get(url).json()
            self.assertEqual(page["entries"], [])
            self.assertEqual(page["reviewRequired"][0]["contractId"], cid)
            self.assertIn("CONTRACT_REVIEW_REQUIRED", self.client.post(claim, json=dict(expectedVersion=1)).text)
            with connect() as db:
                db.execute("UPDATE game.refining_contracts SET quote=%s WHERE id=%s", (Jsonb(q["quote"]), cid))
        with patch("app.application.item_operations.database_time", return_value=r.json()["receipt"]["readyAt"]+1):
            for _ in range(2):
                self.assertEqual(self.client.post(claim,json=dict(expectedVersion=1)).json()["receipt"]["quantity"],2)
        self.assertEqual(self.client.get(url).json()["entries"][0]["status"],"CLAIMED")
        with connect() as db:
            data=db.execute("SELECT data FROM game.players WHERE id=%s",(self.player,)).fetchone()["data"]
        self.assertEqual((data["coins"],data["materials"]["hide"],data["refinedMaterials"]["tanned-leather-low"]),(98,2,2))

        for kind in ("craft", "material", "consumable"):
            self.assertTrue(self.client.get(shop+"catalog?kind="+kind).json()["items"])

        def produce(version, kind, key, material, amount, batch=None):
            args=dict(kind=kind,targetId=key,quantity=1,materialInputs=[dict(materialId=material,quantity=amount)])
            if batch:
                args["batchInputs"]=[dict(batchId=batch,quantity=1)]
            response=self.client.post(shop+"production-quote",json=args)
            self.assertEqual(response.status_code,200,response.text)
            quote=response.json()
            order=dict(args,requestId=str(uuid4()),expectedVersion=version,quoteToken=quote["quoteToken"])
            result=self.client.post(shop+"contracts",json=order)
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(self.client.post(shop+"contracts",json=order).json(),result.json())
            cid=result.json()["receipt"]["contractId"]
            saved=self.client.get("/v1/game/workshop-results/"+order["requestId"]+"?kind="+kind).json()
            self.assertEqual(saved["targetId"],key)
            self.assertEqual(self.client.get(shop+"contracts?kind="+kind).json()["entries"][0]["contractId"],cid)
            table=dict(material="material_craft_contracts",consumable="consumable_craft_contracts",
                       craft="equipment_craft_contracts")[kind]
            if legacy:
                with connect() as db:
                    db.execute(f"UPDATE game.{table} SET quote=quote-'format' WHERE id=%s", (cid,))
                entry = self.client.get(shop+"contracts?kind="+kind).json()["entries"][0]
                self.assertEqual(entry["status"], "IN_PROGRESS")
                with patch("app.application.item_operations.database_time", return_value=result.json()["receipt"]["readyAt"]+1):
                    claim = shop+"contracts/"+cid+"/claim"
                    payload = dict(kind=kind, expectedVersion=version+1)
                    received = self.client.post(claim, json=payload)
                    self.assertEqual(received.status_code, 200, received.text)
                    self.assertEqual(received.json(), self.client.post(claim, json=payload).json())
                return received.json()["receipt"], quote["quote"]
            with connect() as db:
                db.execute(f"UPDATE game.{table} SET started_at=started_at-2000,ready_at=ready_at-2000 WHERE id=%s",(cid,))
            result=self.client.post(shop+"contracts/"+cid+"/claim",json=dict(kind=kind,expectedVersion=version+1))
            self.assertEqual(result.status_code,200,result.text)
            return result.json()["receipt"],quote["quote"]

        cloth,q=produce(2,"material","woven-cloth","reed-thread-low",2)
        self.assertEqual(q["missingMaterialCostP"],9)
        bandage,q=produce(4,"consumable","clean-bandage","clean-water",1,cloth["batchId"])
        self.assertEqual(q["productionResult"]["usage"],"consumable")
        item,q=produce(6,"craft","leather-vest","tanned-leather-low",4)
        self.assertEqual(q["materialAllocation"][0]["consumedQuantity"],2)
        with connect() as db:
            data=db.execute("SELECT data FROM game.players WHERE id=%s",(self.player,)).fetchone()["data"]
        self.assertEqual([b["batchId"] for b in data["productionBatches"]],[bandage["batchId"]])
        self.assertNotIn("tanned-leather-low",data["refinedMaterials"])

    @patch("app.postgres_game_events.timed_event_availability.secrets.randbelow",return_value=0)
    def test_zz_city_timed_quests(self, draw):
        from app.postgres_game_world import initialize
        from psycopg.types.json import Jsonb
        from time import time
        scope = self.open_world_schedule()
        now = int(time())
        pos = dict(column=12,row=13)
        self.client.app.state.fields = {"stonewarm": dict(
            facilities=[dict(facilityId="stonewarm-market",entrance=pos),
                        dict(facilityId="stonewarm-workshop",entrance=pos)],
            worldV2=dict(nameTranslations=dict(ko="돌",en="Stonewarm")))}
        data = dict(mode="FIELD",name="merchant",achievementSeasonId="initial",version=0,coins=400,
                    attributes=dict(body=1, intellect=1, spirit=1),hp=10,materials={"hide":1},skills={},playMode="WORLD_STORY",
                    position=pos,battleId=None,citizenships=[dict(playerId=self.player,cityId="stonewarm",
                    source="initial",startsAt=now-60,expiresAt=now+86400)])
        with connect() as db:
            initialize(db,dict(stonewarm=dict(mapDefinitionId="stonewarm",version=0,status="OPEN",monsters=[])))
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,'stonewarm',%s)",(self.player,Jsonb(data)))
        root = "/v1/game/"
        # 모드 표시만 있는 스토리 저장본에서는 노출 기록도 만들면 안 된다.
        self.assertEqual(self.client.get(root+"timed-events").status_code, 403)
        self.assertEqual(self.client.get(root+"npcs/stonewarm-factor/timed-events").status_code, 403)
        draw.assert_not_called()
        from app.domain import world_channels
        data.update(openWorldOnly=True, **scope)
        with connect() as db:
            self.bind_world_slot(db)
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), self.player))
        self.assertEqual(self.client.get(root+"timed-events").status_code, 403)
        with connect() as db:
            db.execute("UPDATE game.players SET channel=%s WHERE id=%s",
                       (world_channels.channel_for(data, "stonewarm"), self.player))
        offers = self.client.get(root+"npcs/stonewarm-factor/timed-events?language=en")
        self.assertEqual(offers.status_code,200,offers.text)
        entry = offers.json()["entries"][0]
        path = root+"timed-events/"+entry["offerId"]+"/"
        for i,(action,npc) in enumerate([("accept","stonewarm-factor"),("complete","stonewarm-smith")]):
            result = self.client.post(path+action,json=dict(npcId=npc,expectedVersion=i))
            self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.client.get(root+"timed-events").json()["entries"][0]["status"],"COMPLETED")
        with connect() as db:
            saved = db.execute("SELECT data FROM game.players WHERE id=%s",(self.player,)).fetchone()["data"]
            self.assertEqual((saved["version"],saved["coins"]),(2,405))

    def quest_fixture(self):
        from app.postgres_game_world import initialize
        from psycopg.types.json import Jsonb
        from time import time
        now = int(time())
        pos = dict(column=12,row=13)
        dest = dict(column=13,row=13)
        self.client.app.state.fields = {"iseulon": dict(
            facilities=[dict(facilityId="iseulon-guild",entrance=pos),
                        dict(facilityId="iseulon-market",entrance=dest)],
            worldV2=dict(nameTranslations=dict(ko="이슬론", en="Iseulon")))}
        data = dict(mode="FIELD",name="merchant",achievementSeasonId="initial",version=0,coins=400,
                    attributes=dict(body=1, intellect=1, spirit=1),hp=10,materials={"protein-jelly":2},skills=dict(literacy=2),
                    position=pos,battleId=None,citizenships=[dict(playerId=self.player,cityId="iseulon",
                    source="initial",startsAt=now-60,expiresAt=now+86400)])
        with connect() as db:
            initialize(db,dict(iseulon=dict(mapDefinitionId="iseulon",version=0,status="OPEN",monsters=[])))
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,'iseulon',%s)",(self.player,Jsonb(data)))
        root = "/v1/game/"
        self.assertEqual(self.client.get(root+"timed-events").status_code,403)
        self.assertEqual(self.client.get(root+"refining-missions").json()["entries"],[])
        offers = self.client.get(root+"npcs/iseulon-registrar/main-events?language=en&includeDestination=true")
        self.assertEqual(offers.status_code,200,offers.text)
        return root

    def test_account_season_award(self):
        """삭제 전후 목표는 계정에 한 번 적립하고 승계 장비는 현재 캐릭터로 한정한다."""
        self.enable_world_staff()
        from psycopg.types.json import Jsonb
        from app.application import season_points
        from app.repositories import world_seasons
        from app.domain import world_season

        owner = self.player
        old, current = str(uuid4()), str(uuid4())
        data = dict(worldId="award", worldSeasonId="one", worldSeasonStartsAt=313200,
                    worldSeasonPolicyVersion=1, playMode="WORLD_STORY")
        end = data["worldSeasonStartsAt"] + world_season.DURATION
        path = "/v1/world/season-points"
        waiting = dict(balance=0, awards=[], pendingSeasons=[
            dict(worldId="award", seasonId="one", startYear=1970, annualNumber=1)])
        with connect() as db:
            world_seasons.register(db, data)
            db.execute("INSERT INTO game.players(id,data) VALUES (%s,'{}')", (owner,))
            for pid, slot, extra in ((old,"@deleted:"+old,dict(deletedAt=end-10)),
                                     (current,"@world",dict(openWorldOnly=True,battleId="unfinished"))):
                db.execute("INSERT INTO game.players(id,data) VALUES (%s,%s)", (pid,Jsonb(data|extra)))
                db.execute("INSERT INTO game.story_characters(owner_id,season_id,player_id) VALUES (%s,%s,%s)",
                           (owner,slot,pid))
                for city in ("start", "port", "capital"):
                    db.execute("""INSERT INTO game.world_season_evidence VALUES
                        ('award','one',%s,%s,'cities',%s,%s)""", (owner,pid,city,end-20 if pid == old else end-1))
            db.execute("""INSERT INTO game.world_season_evidence
                SELECT 'award','one',%s,%s,'victories',i::text,%s FROM generate_series(11,20) i""",
                (owner,old,end-20))
            from app.postgres_game_inventory import catalog
            from app.application.season_equipment import preview
            gear, archived_gear = str(uuid4()), str(uuid4())
            spec = catalog()["craft"]["leather-vest"]
            for holder, item_id in ((old, archived_gear), (current, gear)):
                db.execute("""INSERT INTO game.equipment_instances
                    (id,owner_player_id,definition_id,definition_version,definition_snapshot,current_durability,
                     max_durability,created_at,origin_contract_id)
                    VALUES (%s,%s,'leather-vest',%s,%s,11,60,1,%s)""",
                    (item_id,holder,spec["version"],Jsonb(spec),str(uuid4())))
                db.execute("""INSERT INTO game.world_equipment_use VALUES ('award','one',%s,%s,%s,%s,false)""",
                           (holder,"old-battle" if holder == old else "battle",end-20 if holder == old else end-2,
                            Jsonb([dict(instanceId=item_id,definitionId="leather-vest")])))
        player = dict(id=current, data=data)
        with api_connection() as db:
            self.assertEqual(preview(db, player, []), dict(settlementPending=True))
            with patch("app.application.season_equipment.database_time", return_value=end-1):
                self.assertFalse(preview(db, player, [])["usageUnderReview"])
        with connect() as db:
            # 새 캐릭터의 첫 승리만 사용 기록이 누락돼 이후 운영 복구 검사를 거친다.
            db.execute("""INSERT INTO game.world_equipment_use
                SELECT 'award','one',%s,i::text,%s,'[]'::jsonb,false FROM generate_series(2,10) i""",
                (current,end-1))
            db.execute("""INSERT INTO game.world_season_evidence
                          SELECT 'award','one',%s,%s,'victories',i::text,%s FROM generate_series(1,10) i""", (owner,current,end-1))
            db.execute("""INSERT INTO game.world_season_evidence
                SELECT 'award','one',%s,%s,'surveys',i::text,%s FROM generate_series(1,3) i""",
                (owner,current,end-1))
        with worker_connection() as worker, patch.object(season_points,"database_time",return_value=end):
            self.assertEqual(season_points.tick(worker), 0)
            with connect() as db:
                db.execute("UPDATE game.players SET data=data-'battleId' WHERE id=%s", (current,))
                self.assertEqual(season_points.tick(worker), 0)
            with patch.object(season_points,"database_time",return_value=end-1):
                self.assertEqual(season_points.tick(worker), 0)
            with self.assertRaises(RuntimeError), worker.transaction():
                season_points.award(worker,dict(world_id="award",season_id="one",owner_id=owner))
                raise RuntimeError("rollback")
            self.assertEqual(self.client.get(path).json(), waiting)
            with api_connection() as db:
                self.assertEqual(preview(db, player, []), dict(settlementPending=True))
            with connect() as db:
                db.execute("SELECT id FROM game.equipment_instances WHERE id=%s FOR UPDATE", (gear,))
                self.assertEqual(season_points.tick(worker), 0)
                self.assertEqual(self.client.get(path).json()["balance"], 0)
            with connect() as db:
                db.execute("""INSERT INTO game.world_season_evidence VALUES
                    ('award','one',%s,%s,'surveys','late',%s)""", (owner, current, end))
            with self.assertLogs(level="ERROR"):
                self.assertEqual(season_points.tick(worker), 0)
            with connect() as db:
                self.assertIsNone(db.execute("SELECT 1 FROM game.world_season_awards WHERE owner_id=%s",
                                             (owner,)).fetchone())
                db.execute("""DELETE FROM game.world_season_evidence WHERE owner_id=%s AND player_id=%s
                              AND goal='surveys' AND source_id='late'""", (owner, current))
            freeze = season_points.freeze_candidates

            def fail_after_freeze(*args):
                freeze(*args)
                raise ValueError("장비 원본 저장 직후 장애")

            with patch.object(season_points, "freeze_candidates", side_effect=fail_after_freeze), self.assertLogs(level="ERROR"):
                self.assertEqual(season_points.tick(worker), 0)
            self.assertEqual(self.client.get(path).json(), waiting)
            with connect() as db:
                self.assertIsNone(db.execute("SELECT 1 FROM game.world_equipment_snapshots WHERE owner_id=%s",
                                             (owner,)).fetchone())
            self.assertEqual(season_points.tick(worker), 1)
        with worker_connection() as worker:
            self.assertEqual(season_points.tick(worker), 0)
        with connect() as db:
            db.execute("UPDATE game.equipment_instances SET current_durability=1 WHERE id=%s", (gear,))
            frozen, = db.execute("SELECT * FROM game.world_equipment_snapshots WHERE owner_id=%s", (owner,)).fetchall()
            self.assertEqual(frozen["player_id"], current)
            self.assertEqual(frozen["equipment"][0]["current_durability"], 11)
            self.assertCountEqual([row["battle_id"] for row in frozen["usage_records"]],
                                  ["battle", *(str(i) for i in range(2,11))])
        with api_connection() as db:
            with self.assertRaises(ValueError):
                preview(db, player, [archived_gear])
            saved = preview(db, player, [gear])
            self.assertTrue(saved["usageUnderReview"])
            self.assertEqual(saved["frozenAt"], end)
            self.assertEqual(saved["candidates"][0]["currentDurability"], 11)
            self.assertEqual(saved["selectedWeightG"], spec["weightG"])
            self.assertNotIn("equipment", saved)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), db.transaction():
                db.execute("SELECT usage_records FROM game.world_equipment_snapshots")
        result = self.client.get(path).json()
        self.assertEqual(result["balance"], 70)
        self.assertNotIn("pendingSeasons", result)
        award, = result["awards"]
        self.assertEqual(award["total"], 70)
        for goal, count, points in (("cities",3,20), ("victories",20,30), ("surveys",3,20)):
            self.assertEqual(award["goals"][goal], dict(count=count, required=10 if goal == "victories" else 3, points=points))
        self.assertEqual(len(award["evidence"]), 29)
        with api_connection() as db:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), db.transaction():
                db.execute("UPDATE game.world_season_awards SET points=100")

        self.check_next_world_season(owner,current,gear,end,data)

    def check_unsettled_season_contracts(self, worker, fields, owner, current, end):
        """장비 대조가 통과해도 미수령 계약이나 만료 대여의 전투가 남으면 전환하지 않는다."""
        from app.application import season_start

        contract, loan = str(uuid4()), str(uuid4())
        with connect() as db:
            db.execute("""INSERT INTO game.refining_contracts
                (id,owner_player_id,facility_id,request_id,quote,started_at,ready_at)
                VALUES (%s,%s,'sample',%s,'{}',%s,%s)""", (contract, current, contract, end-2, end-1))
        self.assertEqual(season_start.tick(worker, fields), 0)
        with connect() as db:
            db.execute("UPDATE game.refining_contracts SET claimed_at=%s WHERE id=%s", (end, contract))
            db.execute("""INSERT INTO game.player_loans
                (id,source_player_id,borrower_account_id,request_id,snapshot,started_at,expires_at,health_state)
                VALUES (%s,%s,%s,%s,'{}',%s,%s,'{"battleId":"unfinished"}')""",
                (loan, current, owner, loan, end-2, end-1))
        self.assertEqual(season_start.tick(worker, fields), 0)
        with connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM game.world_season_starts WHERE player_id=%s",
                                         (current,)).fetchone())
            db.execute("UPDATE game.player_loans SET health_state='{}' WHERE id=%s", (loan,))

    def check_next_world_season(self, owner, current, gear, end, data):
        from datetime import datetime
        from app.application.account_field_points import values
        from psycopg.types.json import Jsonb
        from app.application import season_start
        from app.postgres_game_world import initialize
        from app.application import costumes
        from app.domain import world_season

        account_balance = dict(fp=377, fpFractionHundredths=75, fpPrecisionPolicyVersion=2,
                               fpUpdatedAt=end-179, fpLoginDate=datetime.fromtimestamp(end-1, world_season.SEOUL).date().isoformat())
        fields = dict(iseulon=dict(town=True, spawn=dict(startPoint=dict(column=1,row=2))))
        target = dict(data,serviceStatus="OPEN",worldSeasonId="two",worldSeasonStartsAt=end)
        old = dict(name="traveler",version=42,coins=900,cp=90,sp=70,citizenships=[dict(expiresAt=end+123)],
                   costumeAppearance=dict(costumeId="sample"),materials=dict(hide=10),worldDestination=dict(mapId="lake"))
        legacy = dict(data, **old)
        legacy.pop("citizenships")
        self.assertEqual(season_start.next_character(current, legacy, target, fields, end, None)["citizenships"], [])
        with connect() as db, patch("app.costume_policy.policy",return_value=(target,{})):
            initialize(db,dict(iseulon=dict(mapDefinitionId="iseulon",version=0,status="OPEN",monsters=[])))
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",(Jsonb(old),current))
            db.execute("UPDATE game.players SET data=%s WHERE id=%s",(Jsonb(account_balance),owner))
        with worker_connection() as worker, patch.object(season_start,"policy",return_value=(target,{})), patch.object(
                season_start,"database_time",return_value=end):
            self.assertEqual(season_start.tick(worker,fields),0)
            with connect() as db:
                db.execute("UPDATE game.equipment_instances SET current_durability=11 WHERE id=%s",(gear,))
            self.check_unsettled_season_contracts(worker, fields, owner, current, end)
            with patch.object(season_start.world_equipment, "definition", return_value=None), self.assertLogs(level="WARNING"):
                self.assertEqual(season_start.tick(worker, fields), 0)
            with patch.object(season_start.world_equipment, "grant", side_effect=ValueError("장비 지급 오류")), self.assertLogs(level="ERROR"):
                self.assertEqual(season_start.tick(worker, fields), 0)
            with connect() as db:
                self.assertIsNone(db.execute("SELECT 1 FROM game.world_season_starts WHERE player_id=%s", (current,)).fetchone())
                self.assertIsNone(db.execute("SELECT retired_at FROM game.equipment_instances WHERE id=%s", (gear,)).fetchone()["retired_at"])
                self.assertEqual(db.execute("SELECT data FROM game.players WHERE id=%s", (current,)).fetchone()["data"]["version"], 42)
            self.assertEqual(season_start.tick(worker,fields),1)
            self.assertEqual(season_start.tick(worker,fields),0)
        with connect() as db:
            saved = db.execute("SELECT data,channel FROM game.players WHERE id=%s",(current,)).fetchone()
            self.assertEqual(saved["channel"], "ow:award:two:iseulon")
            fresh = saved["data"]
            self.assertEqual([fresh[k] for k in ("name","version","cp","sp","coins")],["traveler",43,3,3,0])
            self.assertEqual(fresh["worldInheritance"]["sourceSeasonId"],"one")
            self.assertEqual(fresh["citizenships"],old["citizenships"])
            self.assertEqual(fresh["costumeAppearance"],old["costumeAppearance"])
            self.assertFalse(set(fresh).intersection({"fp","materials","worldDestination"}))
            self.assertEqual(db.execute("SELECT data FROM game.players WHERE id=%s",(owner,)).fetchone()["data"],account_balance)
            self.assertEqual(values(fresh), {})
            self.assertEqual(db.execute("SELECT retired_at FROM game.equipment_instances WHERE id=%s",(gear,)).fetchone()["retired_at"],end)
            receipt, = db.execute("SELECT * FROM game.world_season_starts WHERE owner_id=%s",(owner,)).fetchall()
            self.assertEqual(receipt["source_state"]["coins"],900)
            self.assertEqual(receipt["starting_state"],fresh)
            staff, = db.execute("""SELECT e.*, false AS transferred FROM game.equipment_instances e
                                   WHERE owner_player_id=%s AND retired_at IS NULL""", (current,)).fetchall()
            untouched = season_start.world_equipment.untouched
            self.assertTrue(untouched(db, [staff], current, fresh))
            self.assertTrue(untouched(db, [], current, dict(fresh, worldSeasonId="legacy")))
            with db.transaction(force_rollback=True):
                db.execute("UPDATE game.equipment_instances SET retired_at=%s WHERE id=%s", (end, staff["id"]))
                self.assertFalse(untouched(db, [], current, fresh))
            self.assertFalse(untouched(db, [staff, staff], current, fresh))
            for change in (dict(state_version=3), dict(current_durability=19), dict(max_durability=21),
                           dict(definition_version=2), dict(equipped_slot="main_hand"), dict(transferred=True),
                           dict(origin_contract_id="starter-world:award:one:" + str(current))):
                with self.subTest(change=change):
                    self.assertFalse(untouched(db, [staff | change], current, fresh))
        with worker_connection() as worker:
            # 사용 근거가 미결인 캐릭터는 미접속 만료로 전환하지 않는다.
            self.assertFalse(season_start.unclaimed_start(worker,"award","two",owner,current,fresh))

        self.check_equipment_review(owner,current,gear,end,target)

    def check_equipment_review(self, owner, pid, gear, end, target):
        from app import equipment_review_admin as admin
        from app.application import season_start, season_equipment, inheritance_choice
        from app.domain.world_season import DAY, DURATION
        from app.postgres_game_entry import InheritanceChoice
        from psycopg.types.json import Jsonb

        from app.application.characters import require_deletion_settled
        from app.rule_errors import RuleError
        with api_connection() as db:
            data = db.execute("SELECT data FROM game.players WHERE id=%s", (pid,)).fetchone()["data"]
            with self.assertRaises(RuleError) as blocked:
                require_deletion_settled(db, pid, data, end)
            self.assertEqual(blocked.exception.code, "WORLD_SETTLEMENT_PENDING")
        key = ("award","one",owner)
        now = end + DURATION - DAY
        with connect() as db, patch.object(admin,"database_time",return_value=now):
            with self.assertRaises(ValueError):
                admin.review(db,*key,apply=True)
            item = dict(instanceId=gear,definitionId="leather-vest",slot="body",stateVersion=1)
            battle = dict(id="1",status="FINISHED",result="WIN",finishedAt=end-1,lootResult={pid:{}},
                          worldBattleActors=[pid],worldEquipmentActions={pid:dict(needsReview=False,items={gear:item})})
            db.execute("INSERT INTO game.battles VALUES ('1','ow:award:wrong:iseulon',%s)",(Jsonb(battle),))
            db.execute("INSERT INTO game.rewards VALUES ('1',%s,0,0)",(pid,))
            with self.assertRaises(ValueError):
                admin.review(db,*key,apply=True)
            db.execute("UPDATE game.battles SET channel='ow:award:one:iseulon' WHERE id='1'")
            self.assertEqual(admin.review(db,*key),dict(resolvedAt=None,candidateCount=1))
            self.assertFalse(db.execute("SELECT 1 FROM game.world_equipment_reviews WHERE owner_id=%s",(owner,)).fetchone())
            with db.transaction(force_rollback=True):
                admin.review(db,*key,apply=True)
            result = admin.review(db,*key,apply=True)
            self.assertEqual(result,dict(resolvedAt=now,candidateCount=1))
            self.assertEqual(admin.review(db,*key,apply=True),result)
            self.assertTrue(db.execute("SELECT usage_under_review FROM game.world_equipment_snapshots WHERE owner_id=%s",
                                       (owner,)).fetchone()["usage_under_review"])
        with api_connection() as db, patch("app.costume_policy.policy",return_value=(target,{})), patch.object(
                inheritance_choice,"policy",return_value=(target,{})), patch.object(
                inheritance_choice,"database_time",return_value=now):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), db.transaction():
                db.execute("SELECT recovered_records FROM game.world_equipment_reviews")
            player = db.execute("SELECT * FROM game.players WHERE id=%s FOR UPDATE",(pid,)).fetchone()
            self.assertEqual(player["data"]["version"],44)
            require_deletion_settled(db, pid, player["data"], now)
            preview = season_equipment.preview(db,player,[gear],now=now)
            self.assertFalse(preview["usageUnderReview"])
            self.assertEqual(preview["usageRecoveredAt"],now)
            self.assertEqual(preview["choiceEndsAt"],now+7*DAY)
            self.assertEqual(preview["candidates"][0]["battleId"],"1")
            with worker_connection() as worker:
                self.assertTrue(season_start.unclaimed_start(worker,"award","two",owner,pid,player["data"]))
            body = InheritanceChoice(characterId=pid,instanceIds=[gear],sourceSeasonId="one",targetSeasonId="two",
                                     expectedVersion=44,requestId=str(uuid4()),skip=False)
            receipt = inheritance_choice.confirm(db,owner,player,body)
            self.assertEqual(receipt["instanceIds"],[gear])
            self.assertEqual(inheritance_choice.confirm(db,owner,player,body),receipt)

    def test_annual_world_season_numbers(self):
        from datetime import datetime
        from app.domain import world_season
        from app.postgres_game_world import initialize
        from app.repositories.world_seasons import public_number

        start = int(datetime(2023, 9, 11, tzinfo=world_season.SEOUL).timestamp())
        series = dict(worldId="annual", serviceStatus="OPEN", worldSeasonPolicyVersion=1)
        with connect() as db, patch("app.costume_policy.policy", return_value=(series, {})):
            for n, (year, number) in enumerate(((2023,1),(2024,1),(2024,2),(2024,3),(2024,4),(2025,1))):
                series.update(worldSeasonId=f"cycle-{n}", worldSeasonStartsAt=start+n*world_season.DURATION)
                for _ in range(2):
                    initialize(db, {})
                    self.assertEqual(public_number(db, series), dict(startYear=year, annualNumber=number))
            series["worldSeasonPolicyVersion"] = 2
            with self.assertRaises(ValueError):
                initialize(db, {})
            series.update(worldId="independent", worldSeasonId="other")
            initialize(db, {})
            self.assertEqual(public_number(db, series), dict(startYear=2025, annualNumber=1))

    def open_world_schedule(self):
        from datetime import datetime, timedelta
        from app.application import costumes
        from app.domain import world_season

        today = datetime.now(world_season.SEOUL)
        monday = (today - timedelta(days=today.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        scope = dict(worldId="sample", worldSeasonId="first", worldSeasonStartsAt=int(monday.timestamp()),
                     worldSeasonPolicyVersion=1)
        series, outfits = costumes.policy()
        series = dict(series, **scope, serviceStatus="OPEN")
        for module in ("app.costume_policy", "app.application.costumes"):
            self.enterContext(patch(module + ".policy", return_value=(series, outfits)))
        return scope

    def bind_world_slot(self, db):
        db.execute("INSERT INTO game.story_characters(owner_id,season_id,player_id,selected) VALUES (%s,'@world',%s,true)",
                   (self.player, self.player))
        db.execute("UPDATE game.cognito_players SET open_world_player_id=%s WHERE player_id=%s",
                   (self.player, self.player))

    def world_guild_fixture(self):
        from app.postgres_game_world import initialize
        from psycopg.types.json import Jsonb

        root = self.quest_fixture()
        scope = self.open_world_schedule()
        channel = "ow:sample:first:iseulon"
        with connect() as db:
            initialize(db, {"iseulon": dict(mapDefinitionId="iseulon", version=0, status="OPEN", monsters=[])})
            data = dict(scope, openWorldOnly=True, playMode="WORLD_STORY")
            db.execute("UPDATE game.players SET channel=%s,data=data||%s WHERE id=%s",
                       (channel, Jsonb(data), self.player))
            self.bind_world_slot(db)
        return root

    def world_workshop_close_fixture(self):
        """공유 검사 DB에서 시계를 앞당겨도 다른 검사의 계정까지 마감하지 않는다."""
        from app.application import season_points

        self.world_guild_fixture()
        pending = season_points.pending

        def account_pending(db, now):
            return [row for row in pending(db, now) if row["owner_id"] == self.player]

        self.enterContext(patch.object(season_points, "pending", account_pending))
        self.client.app.state.fields["iseulon"]["facilities"].append(
            dict(facilityId="iseulon-workshop", entrance=dict(column=12, row=13)))
        return "/v1/game/workshops/iseulon-workshop/"

    def test_world_field_gear_delivery(self):
        """일회용 시민 계정에서 실제 제작 계약과 수령을 반복해도 한 개만 남는다."""
        from app.postgres_game_production import recipes
        from psycopg.types.json import Jsonb

        path = self.world_workshop_close_fixture()
        with connect() as db:
            data = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            data["coins"] = 1000
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), self.player))
        for key in ("dissection-knife", "slime-pudding", "reed-boots", "camp-tarp", "monster-incense", "starlight-scope"):
            kind = "craft" if key in recipes("craft") else "consumable"
            response = self.client.get(path+"catalog", params=dict(kind=kind))
            self.assertIn(key, [entry["id"] for entry in response.json()["items"]])
            args = dict(kind=kind, targetId=key, quantity=1, materialInputs=recipes(kind)[key]["recipe"])
            quote = self.client.post(path+"production-quote", json=args)
            self.assertEqual(quote.status_code, 200, quote.text[:200])
            order = dict(args, requestId=str(uuid4()), expectedVersion=data["version"], quoteToken=quote.json()["quoteToken"])
            result = self.client.post(path+"contracts", json=order)
            self.assertEqual(result.status_code, 200, result.text[:200])
            self.assertEqual(self.client.post(path+"contracts", json=order).json(), result.json())
            receipt = result.json()["receipt"]
            claim = path+"contracts/"+receipt["contractId"]+"/claim"
            payload = dict(kind=kind, expectedVersion=data["version"]+1)
            with patch("app.application.item_operations.database_time", return_value=receipt["readyAt"]+1):
                first = self.client.post(claim, json=payload)
                self.assertEqual(first.status_code, 200, first.text[:200])
                self.assertEqual(self.client.post(claim, json=payload).json(), first.json())
            with connect() as db:
                data = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
                if kind == "craft":
                    count = db.execute("SELECT count(*) AS n FROM game.equipment_instances WHERE owner_player_id=%s AND definition_id=%s", (self.player,key)).fetchone()["n"]
                else:
                    count = sum(batch["quantity"] for batch in data["productionBatches"] if batch["productionResult"]["productId"] == key)
                self.assertEqual(count, 1)

        from app.domain import world_gear
        with connect() as db:
            rows = db.execute("SELECT id,state_version,definition_id FROM game.equipment_instances WHERE owner_player_id=%s", (self.player,)).fetchall()
        for index, row in enumerate(rows, 1):
            args = dict(requestId=str(uuid4()), expectedVersion=data["version"], instanceId=row["id"],
                        expectedInstanceVersion=row["state_version"], slot=f"accessory_{index}")
            equipped = self.client.post("/v1/game/equipment/loadout", json=args)
            self.assertEqual(equipped.status_code, 200, equipped.text[:200])
            with connect() as db:
                data = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            self.assertTrue(world_gear.equipped(data, row["definition_id"]))
        self.assertEqual(len(rows), 4)
        with connect() as db:
            data["hp"] = 1
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), self.player))
        self.client.app.state.fields["iseulon"]["town"] = True
        for key in ("slime-pudding", "monster-incense"):
            batch = next(b for b in data["productionBatches"] if b["productionResult"]["productId"] == key)
            args = dict(requestId=str(uuid4()), expectedVersion=data["version"], itemId="production-batch:"+batch["batchId"])
            url = "/v1/game/consumables/use"
            response = self.client.post(url, json=args)
            if key == "monster-incense":
                self.assertEqual(response.status_code, 409, response.text[:200])
            else:
                self.assertEqual(response.status_code, 200, response.text[:200])
                self.assertEqual(self.client.post(url, json=args).json(), response.json())
            with connect() as db:
                data = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            self.assertEqual(data["hp"], 4)
            self.assertEqual(len(data["productionBatches"]), 1)

    def test_world_repair_before_inheritance_snapshot(self):
        """마감 전 사용한 장비의 수리 결과를 확정한 다음 같은 개체를 승계 후보로 고정한다."""
        from app.application import season_points
        from app.domain import world_season
        from app.postgres_game_inventory import catalog
        from psycopg.types.json import Jsonb

        path = self.world_workshop_close_fixture()
        gear = str(uuid4())
        spec = catalog()["craft"]["leather-vest"]
        with connect() as db:
            data = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            end = world_season.schedule(data)["endsAt"]
            data["citizenships"][0]["expiresAt"] = end+1
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), self.player))
            db.execute("""INSERT INTO game.equipment_instances
                (id,owner_player_id,definition_id,definition_version,definition_snapshot,current_durability,
                 max_durability,created_at,origin_contract_id)
                VALUES (%s,%s,'leather-vest',%s,%s,11,60,%s,%s)""",
                (gear, self.player, spec["version"], Jsonb(spec), end-100, str(uuid4())))
            db.execute("""INSERT INTO game.world_equipment_use VALUES ('sample','first',%s,'battle',%s,%s,false)""",
                       (self.player, end-10, Jsonb([dict(instanceId=gear, definitionId="leather-vest")])))
        repair = dict(kind="repair", targetId=gear, quantity=1)
        estimate = self.client.get(path+"quote", params=repair)
        self.assertEqual(estimate.status_code, 200, estimate.text[:250])
        quote = estimate.json()["quote"]
        order = dict(repair, requestId=str(uuid4()), expectedVersion=data["version"],
                     expectedInstanceVersion=quote["instanceVersion"], quoteToken=estimate.json()["quoteToken"])
        with patch("app.application.item_operations.database_time", return_value=end-1):
            result = self.client.post(path+"contracts", json=order)
        self.assertEqual(result.status_code, 200, result.text[:250])
        receipt = result.json()["receipt"]
        ready = receipt["readyAt"]
        self.assertGreater(ready, end)
        with worker_connection() as worker:
            with patch.object(season_points, "database_time", return_value=end):
                self.assertEqual(season_points.tick(worker), 0)
            with patch.object(season_points, "database_time", return_value=ready):
                # 예약이 다른 계약으로 교체된 동안에는 수리도 승계 후보 고정도 허용하지 않는다.
                with connect() as db:
                    db.execute("UPDATE game.equipment_instances SET reservation_id=%s WHERE id=%s",
                               (str(uuid4()), gear))
                self.assertEqual(season_points.tick(worker), 0)
                with connect() as db:
                    self.assertIsNone(db.execute("SELECT 1 FROM game.world_equipment_snapshots WHERE player_id=%s",
                                                 (self.player,)).fetchone())
                    db.execute("UPDATE game.equipment_instances SET reservation_id=%s WHERE id=%s",
                               (receipt["contractId"], gear))
                self.assertEqual(season_points.tick(worker), 1)
                self.assertEqual(season_points.tick(worker), 0)
        with connect() as db:
            snapshot = db.execute("""SELECT equipment,candidates FROM game.world_equipment_snapshots
                WHERE player_id=%s""", (self.player,)).fetchone()
            item, = snapshot["equipment"]
            candidate, = snapshot["candidates"]
            self.assertIsNone(item["reservation_id"])
            self.assertEqual((item["id"], candidate["instanceId"], candidate["status"]), (gear, gear, "candidate"))
            self.assertEqual((candidate["currentDurability"], candidate["maxDurability"]), (59, 59))
            events = db.execute("""SELECT event_kind FROM game.equipment_history
                WHERE instance_id=%s AND source_id=%s ORDER BY state_version""",
                (gear, receipt["contractId"])).fetchall()
            self.assertEqual([e["event_kind"] for e in events], ["REPAIR_RESERVED", "REPAIRED"])

    def test_closed_world_finishes_workshop_once(self):
        """마감 직전 접수된 정제는 완료 시각까지 보류하고 이전 시즌 가방에만 한 번 반영한다."""
        from app.application import season_points
        from app.domain import world_season
        from psycopg.types.json import Jsonb

        path = self.world_workshop_close_fixture()
        with connect() as db:
            data = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            end = world_season.schedule(data)["endsAt"]
            data["citizenships"][0]["expiresAt"] = end+10
            data["materials"] = dict(hide=4)
            data["refinedMaterials"] = {"tanned-leather-low":4}
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), self.player))
        params = dict(collectionId="hide", grade="low", quantity=2)
        quote = self.client.get(path+"refining-quote", params=params).json()
        body = dict(params, requestId=str(uuid4()), expectedVersion=data["version"], quoteToken=quote["quoteToken"])
        with patch("app.application.item_operations.database_time", return_value=end-1):
            created = self.client.post(path+"refining-contracts", json=body)
        self.assertEqual(created.status_code, 200, created.text[:250])
        receipt = created.json()["receipt"]
        craft = dict(kind="craft", targetId="leather-vest", quantity=1,
                     materialInputs=[dict(materialId="tanned-leather-low", quantity=4)])
        estimate = self.client.post(path+"production-quote", json=craft).json()
        order = dict(craft, requestId=str(uuid4()), expectedVersion=created.json()["version"],
                     quoteToken=estimate["quoteToken"])
        with patch("app.application.item_operations.database_time", return_value=end-1):
            equipment = self.client.post(path+"contracts", json=order)
        self.assertEqual(equipment.status_code, 200, equipment.text[:250])
        crafted = equipment.json()["receipt"]
        ready = max(receipt["readyAt"], crafted["readyAt"])
        self.assertGreater(ready, end)
        with worker_connection() as worker:
            with patch.object(season_points, "database_time", return_value=end):
                self.assertEqual(season_points.tick(worker), 0)
            with patch.object(season_points, "database_time", return_value=ready):
                # 두 번째 계약의 원본이 다르면 먼저 처리한 정제까지 수령 대기로 남긴다.
                with connect() as db:
                    db.execute("UPDATE game.equipment_craft_contracts SET definition_id='other' WHERE id=%s",
                               (crafted["contractId"],))
                self.assertEqual(season_points.tick(worker), 0)
                with connect() as db:
                    self.assertIsNone(db.execute("SELECT claimed_at FROM game.refining_contracts WHERE id=%s",
                                                 (receipt["contractId"],)).fetchone()["claimed_at"])
                    db.execute("UPDATE game.equipment_craft_contracts SET definition_id=%s WHERE id=%s",
                               (craft["targetId"], crafted["contractId"]))
                with self.assertRaises(RuntimeError), worker.transaction():
                    self.assertEqual(season_points.tick(worker), 1)
                    raise RuntimeError("rollback")
                with connect() as db:
                    self.assertIsNone(db.execute("SELECT claimed_at FROM game.refining_contracts WHERE id=%s",
                                                 (receipt["contractId"],)).fetchone()["claimed_at"])
                self.assertEqual(season_points.tick(worker), 1)
                self.assertEqual(season_points.tick(worker), 0)
        with connect() as db:
            final = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            self.assertEqual(final["version"], equipment.json()["version"]+1)
            self.assertEqual(final["refinedMaterials"], {
                receipt["quote"]["outputMaterial"]["materialId"]:receipt["quote"]["outputQuantity"]})
            item, = db.execute("""SELECT definition_id FROM game.equipment_instances
                WHERE owner_player_id=%s AND origin_contract_id=%s""", (self.player, crafted["contractId"])).fetchall()
            self.assertEqual(item["definition_id"], "leather-vest")
            self.assertEqual(final["worldSeasonId"], data["worldSeasonId"])

    def test_learning_transactions(self):
        """실제 명령 영수증·캐릭터 잠금·저장 실패를 같은 공개 월드에서 대조한다."""
        from psycopg.types.json import Jsonb
        from app.domain import swordplay
        from app.domain.skill_loadout import ActionSource
        from app.learning_policy import compile_policy, fingerprint

        root = self.world_guild_fixture()
        study = root + "knowledge/study"
        practice = root + "actions/practice"
        review = root + "battle-reviews"
        bookshop = "iseulon-bookshop"
        names = dict(ko="연습", en="Training")
        location = dict(facilityId=bookshop, facilityNames=names)
        drill = dict(names=names, steps=[dict(ko="들기", en="Raise"), dict(ko="내리기", en="Lower")])
        mapping = dict(physical_activity="base", longsword_technique="blade")
        document = dict(mappingVersion=1, legacyMapping=mapping, actionKnowledge=mapping,
                        definitions=[dict(knowledgeId=key, entryRequirements={}, growthRequirements=dict(body="half"))
                                     for key in ("base", "blade", "study")],
                        independentStudies=dict(study=dict(location, names=names)),
                        actionLessons=[dict(actionId=key, minimumAttributes={},
                                            routes=["lesson", "battle", "card"] if key == swordplay.CUT
                                            else ["lesson", "battle"])
                                       for key in swordplay.TECHNIQUES if key != swordplay.BODY_GUARD],
                        cardExercises={"sample": {1: swordplay.CUT}},
                        actionDrills={swordplay.CUT: dict(card=drill),
                                      swordplay.SWORD_GUARD: dict(lesson=dict(drill, **location))})
        policy = compile_policy(document, swordplay.TECHNIQUES)
        self.enterContext(patch("app.learning_policy.published_policy", return_value=policy))
        levels = dict(physical_activity=1)
        sample = dict(grantsSkill="longsword_technique", literacyRequired=0, version=1)
        data = dict(skills=levels, skillGrowthBaselines=levels, sp=10, cp=0, cpGeneral=0, cpSeasonal=0,
                    knowledgeMigration=dict(version=1, mappingVersion=1, mappingHash=fingerprint(mapping),
                                            policyHash=policy.release_hash),
                    knowledgeLevels=dict(base=1), knowledgeGrowthBaselines=dict(base=1),
                    learnedActions={}, battleActionLoadout=[], skillCards=dict(sample=dict(definitionSnapshot=sample)))
        with connect() as db:
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s", (Jsonb(data), self.player))

        def saved():
            with connect() as db:
                return db.execute("SELECT data,head FROM game.players WHERE id=%s", (self.player,)).fetchone()

        def request(version, **body):
            return dict(requestId=str(uuid4()), expectedVersion=version, **body)

        def submit(path, body):
            result = self.client.post(path, json=body)
            self.assertEqual(result.status_code, 200, result.text[:400])
            self.assertEqual(self.client.post(path, json=body).json(), result.json())
            return result.json()["state"]["me"]

        initial = saved()
        entry = request(0, knowledgeId="study", targetLevel=0, facilityId=bookshop)
        self.assertIn("FACILITY_ACCESS_REQUIRED", self.client.post(study, json=entry).text)
        self.assertEqual(saved(), initial)
        self.client.app.state.fields["iseulon"]["facilities"].append(
            dict(facilityId=bookshop, entrance=dict(column=12, row=13)))
        submit(study, entry)
        growth = request(1, knowledgeId="study", targetLevel=1)
        before = saved()
        with patch("app.application.item_operations.append_state", side_effect=RuntimeError("rollback")):
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                self.client.post(study, json=growth)
        self.assertEqual(saved(), before)
        self.assertEqual(submit(study, growth)["sp"], 9)
        self.assertEqual(self.client.post(study, json=dict(growth, targetLevel=2)).status_code, 409)
        me = submit("/v1/accounts/me/skill-cards/sample/use", request(2))
        self.assertEqual(me["skills"]["longsword_technique"], 0)
        self.assertEqual(me["practiceChoices"], [])
        for version in (3, 4):
            me = submit("/v2/players/me/skills", request(version, skill="longsword_technique"))
        self.assertEqual(me["learnedActionIds"], [])

        def demonstrate(version, action, source, facility=None):
            body = request(version, actionId=action, sourceKind=source, facilityId=facility, eventId=None, moves=[])
            choices = submit(practice, body)["practiceChoices"]
            choice = next(row for row in choices if row["actionId"] == action)
            return request(version+1, actionId=action, sourceKind=source, facilityId=facility,
                           eventId=choice["eventId"], moves=[step["moveId"] for step in choice["steps"]])

        card = demonstrate(5, swordplay.CUT, "card")
        before = saved()
        self.assertEqual(self.client.post(practice, json=dict(card, moves=card["moves"][::-1])).status_code, 409)
        self.assertEqual(saved(), before)
        me = submit(practice, card)
        self.assertEqual(me["learnedActionIds"], [swordplay.CUT])
        self.assertEqual(me["battleActionLoadout"], [])
        lesson = demonstrate(7, swordplay.SWORD_GUARD, "lesson", bookshop)
        battle_id = str(uuid4())
        before = saved()["data"]
        policy.lessons.offer(before, self.player, ActionSource.BATTLE, battle_id, [swordplay.SWORD_GUARD])
        with connect() as db:
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(before), self.player))
        battle = request(8, battleId=battle_id, actionId=swordplay.SWORD_GUARD)
        with ThreadPoolExecutor(2) as pool:
            tasks = [pool.submit(self.client.post, path, json=body) for path, body in
                     ((practice, lesson), (review, battle))]
            results = [task.result() for task in tasks]
        self.assertEqual(sorted(res.status_code for res in results), [200, 409])
        final = saved()
        self.assertEqual(final["head"], initial["head"] + 9)
        self.assertEqual(final["data"]["version"], 9)
        self.assertEqual(final["data"]["sp"], before["sp"])
        self.assertEqual(set(final["data"]["learnedActions"]), {swordplay.CUT, swordplay.SWORD_GUARD})
        self.assertEqual(final["data"]["skillCards"], {})
        self.assertEqual(sum("selectedActionId" in row for row in final["data"]["actionOpportunities"].values()), 2)
        slots = [swordplay.SWORD_GUARD, swordplay.CUT]
        me = submit("/v2/players/me/skill-loadout", request(9, skills=["longsword_technique"], actionIds=slots))
        self.assertEqual(me["battleActionLoadout"], slots)

    def test_world_first_lesson(self):
        from psycopg.types.json import Jsonb

        root = self.world_guild_fixture()
        lesson = root + "bookshops/iseulon-bookshop/first-lesson"
        growth = "/v2/players/me/skills"

        def prepare(**values):
            with connect() as db:
                db.execute("UPDATE game.players SET data=data||%s WHERE id=%s", (Jsonb(values), self.player))

        def saved():
            with connect() as db:
                return db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]

        def submit(path, version, **values):
            body = dict(requestId=str(uuid4()), expectedVersion=version, **values)
            response = self.client.post(path, json=body)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(self.client.post(path, json=body).json(), response.json())
            return response.json()

        prepare(skills={}, skillGrowthBaselines={}, coins=0, sp=4, cp=3, cpGeneral=0, cpSeasonal=3,
                citizenships=[], skillCards={})
        denied = self.client.post(lesson, json=dict(requestId=str(uuid4()), expectedVersion=0))
        self.assertIn("FACILITY_ACCESS_REQUIRED", denied.text)
        self.assertEqual(saved()["skills"], {})
        self.client.app.state.fields["iseulon"]["facilities"].append(
            dict(facilityId="iseulon-bookshop", entrance=dict(column=12, row=13)))
        self.assertEqual(submit(lesson, 0)["receipt"], dict(learned=True, skillId="literacy", level=0))
        self.assertFalse(submit(lesson, 1)["receipt"]["learned"])
        self.assertEqual(saved()["sp"], 4)
        submit(growth, 2, skill="literacy")
        submit(growth, 3, skill="literacy")
        prepare(skillCards={"sample": dict(definitionSnapshot=dict(grantsSkill="scouting", literacyRequired=2))})
        submit("/v1/accounts/me/skill-cards/sample/use", 4)
        submit(growth, 5, skill="scouting")
        self.assertFalse(submit(lesson, 6)["receipt"]["learned"])
        data = saved()
        self.assertEqual(data["skills"], dict(literacy=2, scouting=1))
        self.assertEqual((data["sp"], data["coins"], data["skillCards"]), (0, 0, {}))

    def test_world_delivery_material_race(self):
        """같은 사냥 배치의 가용 원물 둘을 납품·정제·판매 중 한 곳에만 사용한다."""
        from contextlib import contextmanager
        from threading import Barrier
        from psycopg.types.json import Jsonb
        from app.domain import raw_stock, world_drops, world_season

        self.world_guild_fixture()
        fields = self.client.app.state.fields
        fields["iseulon"]["facilities"].append(dict(facilityId="iseulon-workshop", entrance=dict(column=12,row=13)))
        key = "protein-jelly"
        fields["moss-clearing"] = dict(slots=dict(m=dict(encounter=dict(speciesId="slime"))),
            drops=dict(slime=dict(materials=[dict(materialId=k, chanceBasisPoints=7000) for k in (key,"moss-shell")])))
        with connect() as db:
            data = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            battle = dict(id=str(uuid4()), units=[dict(id="x", side="enemy", appearance="slime")],
                          worldBattleActors=[self.player], participants=[self.player], worldFinishes=dict(x={}),
                          lootRolls=[dict(unitId="x", speciesId="slime", materialId=key, quantity=3, preservation="normal")])
            world_drops.grant(data, battle, self.player, [dict(materialId=key, quantity=3)], 1)
            protected, batch = data["rawMaterialBatches"][key]
            protected["protected"] = True
            batch["reservedQuantity"] = 1
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), self.player))

        delivery = "/v1/world/deliveries/"
        guild = "/v1/game/guilds/iseulon-guild/"
        workshop = "/v1/game/workshops/iseulon-workshop/"
        opened = self.client.post(delivery+"open", json=dict(facilityId="iseulon-guild", requestId=str(uuid4()), expectedVersion=0))
        self.assertEqual(opened.status_code, 200, opened.text[:200])
        board = opened.json()["state"]["me"]["worldGuild"]["delivery"]
        self.assertIn(key, [entry["materialId"] for entry in board["choices"]])
        submit = dict(facilityId="iseulon-guild", worldId="sample", worldSeasonId="first",
                      day=board["day"], materialId=key, preservation="normal")
        quote = self.client.get(guild+"material-quote", params=dict(materialId=key, quantity=2))
        self.assertEqual(quote.status_code, 200, quote.text[:250])
        sale = {k:quote.json()[k] for k in ("materialId","quantity","policyVersion","unitPriceP")}
        sale["rawBatch"] = {k:batch[k] for k in ("batchId","version","source")}
        refine = dict(collectionId=key, grade="low", quantity=1)
        estimate = self.client.get(workshop+"refining-quote", params=refine)
        self.assertEqual(estimate.status_code, 200, estimate.text[:250])
        self.assertEqual(estimate.json()["quote"]["inputQuantity"], 2)
        refine["quoteToken"] = estimate.json()["quoteToken"]
        orders = [(delivery+"submit",submit), (guild+"material-sales",sale), (workshop+"refining-contracts",refine)]
        # 세 명령이 모두 단독으로는 승인되는지 같은 시작 상태에서 검증한다.
        @contextmanager
        def rollback_command():
            with api_connection() as db, db.transaction(force_rollback=True):
                yield db

        with (patch("app.application.world_entry.connect", rollback_command),
              patch("app.application.item_operations.connect", rollback_command)):
            for path, values in orders:
                probe = self.client.post(path, json=dict(values, requestId=str(uuid4()), expectedVersion=1))
                self.assertEqual(probe.status_code, 200, (path, probe.text[:250]))

        gate = Barrier(len(orders))

        def send(entry):
            path, values = entry
            body = dict(values, requestId=str(uuid4()), expectedVersion=1)
            gate.wait(timeout=10)
            return path, body, self.client.post(path, json=body)

        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(send, orders))
        self.assertCountEqual([r.status_code for _,_,r in results], [200,409,409], [r.text[:180] for _,_,r in results])
        end = world_season.schedule(data)["endsAt"]
        with (patch("app.application.item_operations.database_time", return_value=end),
              patch("app.application.world_entry.database_time", return_value=end)):
            for path, body, response in results:
                replay = self.client.post(path, json=body)
                if response.status_code == 200:
                    self.assertEqual(replay.json(), response.json())
                else:
                    self.assertEqual(replay.status_code, 409)
                new = dict(body, requestId=str(uuid4()), expectedVersion=2)
                self.assertEqual(self.client.post(path, json=new).json()["code"], "WORLD_SEASON_CLOSED")
        with connect() as db:
            saved = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            sales = db.execute("SELECT id FROM game.guild_material_sales WHERE owner_player_id=%s", (self.player,)).fetchall()
            contracts = db.execute("SELECT id FROM game.refining_contracts WHERE owner_player_id=%s", (self.player,)).fetchall()
        won = [int(response.status_code == 200) for _,_,response in results]
        self.assertEqual([len(saved["worldGuildLedger"]["awards"]), len(sales), len(contracts)], won)
        self.assertEqual((saved["version"], saved["materials"][key], raw_stock.available(saved,key)), (2,3,0))
        expected_batch = dict(batch, version=2, quantity=1, itemSequences=batch["itemSequences"][:1])
        self.assertEqual(saved["rawMaterialBatches"][key], [protected,expected_batch])
        delta = won[1]*quote.json()["totalPriceP"] - won[2]*estimate.json()["quote"]["costP"]
        self.assertEqual(saved["coins"], data["coins"]+delta)

    def test_world_delivery(self):
        from psycopg.types.json import Jsonb
        from app.domain import world_drops
        self.world_guild_fixture()
        self.client.app.state.fields["moss-clearing"] = dict(
            slots=dict(m=dict(encounter=dict(speciesId="slime"))),
            drops=dict(slime=dict(materials=[dict(materialId=k, chanceBasisPoints=7000)
                                             for k in ("protein-jelly", "moss-shell")])))
        with connect() as db:
            data = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            for key in ("protein-jelly", "moss-shell"):
                battle = dict(id=str(uuid4()), units=[dict(id="x", side="enemy", appearance="slime")],
                              worldBattleActors=[self.player], participants=[self.player], worldFinishes=dict(x={}),
                              lootRolls=[dict(unitId="x", speciesId="slime", materialId=key, quantity=1, preservation="intact")])
                world_drops.grant(data, battle, self.player, [dict(materialId=key, quantity=1)], 1)
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), self.player))
        body = dict(facilityId="iseulon-guild", requestId=str(uuid4()), expectedVersion=0)
        path = "/v1/world/deliveries/"
        opened = self.client.post(path+"open", json=body)
        self.assertEqual(opened.status_code, 200, opened.text[:240])
        board = opened.json()["state"]["me"]["worldGuild"]["delivery"]
        self.assertEqual(len(board["choices"]), 2)
        orders = [dict(body, expectedVersion=1, requestId=str(uuid4()), worldId="sample", worldSeasonId="first",
                       day=board["day"], materialId=item["materialId"], preservation="intact") for item in board["choices"]]
        def send(order):
            return self.client.post(path+"submit", json=order)
        stale = send(dict(orders[0], day="2000-01-01", requestId=str(uuid4())))
        self.assertEqual(stale.status_code, 409)
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(send, orders))
        self.assertEqual(sorted(r.status_code for r in replies), [200, 409])
        index = next(i for i, reply in enumerate(replies) if reply.status_code == 200)
        receipt = replies[index].json()["deliveryReceipt"]
        self.assertEqual(send(orders[index]).json()["deliveryReceipt"], receipt)
        self.assertEqual(receipt["guildPointsEarned"], 1)
        with connect() as db:
            saved = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
        self.assertEqual(sum(saved["materials"].values()), 3)
        self.assertEqual(saved["coins"], data["coins"])
        self.assertEqual(len(saved["worldGuildLedger"]["awards"]), 1)

    def test_world_guild_settings(self):
        from app.domain import world_guild
        from psycopg.types.json import Jsonb

        self.world_guild_fixture()
        path = "/v1/world/guild-settings"
        body = dict(facilityId="iseulon-guild", preferences=["ready", "local", "season"],
                    showTitle=True, requestId=str(uuid4()), expectedVersion=0)
        self.assertEqual(self.client.post(path, json=body).status_code, 409)
        with connect() as db:
            data = db.execute("SELECT data FROM game.players WHERE id=%s FOR UPDATE", (self.player,)).fetchone()["data"]
            ledger = world_guild.current_ledger(data)
            ledger["awards"]["prior"] = dict(activity="weeklySurvey", sourceId="prior", points=150, earnedAt=1)
            data["worldGuildLedger"] = ledger
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), self.player))
        response = self.client.post(path, json=body)
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assert_equivalent_response(response.json(), self.client.post(path, json=body).json())
        benefits = self.client.get("/v1/game/state").json()["me"]["worldGuild"]["benefits"]
        self.assertTrue(benefits["showTitle"])
        self.assertEqual(benefits["preferences"], body["preferences"])
        invalid = dict(body, preferences=["ready", "ready"], requestId=str(uuid4()), expectedVersion=1)
        self.assertEqual(self.client.post(path, json=invalid).status_code, 409)

    def test_world_region_report(self):
        from psycopg.types.json import Jsonb
        from app.domain import world_guild
        from app.channel_jobs import database_time

        self.world_guild_fixture()
        path = "/v1/world/region-reports"
        body = dict(facilityId="iseulon-guild", mapId="lake", requestId=str(uuid4()), expectedVersion=0)
        self.assertEqual(self.client.post(path, json=body).status_code, 409)
        with connect() as db:
            data = db.execute("SELECT data FROM game.players WHERE id=%s FOR UPDATE", (self.player,)).fetchone()["data"]
            world_guild.record_survey(data, database_time(db), "private-request", "lake")
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), self.player))
        response = self.client.post(path, json=body)
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assert_equivalent_response(response.json(), self.client.post(path, json=body).json())
        guild = response.json()["state"]["me"]["worldGuild"]
        self.assertEqual(guild["points"], 1)
        self.assertTrue(guild["regions"][0]["reportedAt"])
        self.assertNotIn("private-request", str(guild))
        duplicate = dict(body, requestId=str(uuid4()), expectedVersion=1)
        self.assertEqual(self.client.post(path, json=duplicate).status_code, 409)

    def test_world_research_report(self):
        from psycopg.types.json import Jsonb
        self.world_guild_fixture()
        self.client.app.state.fields["iseulon"]["facilities"].append(
            dict(facilityId="iseulon-workshop", entrance=dict(column=14, row=13)))
        self.enterContext(patch("app.runtime_fields.runtime_fields", return_value=self.client.app.state.fields))
        path = "/v1/world/research-reports"
        body = dict(facilityId="iseulon-guild", speciesId="slime", requestId=str(uuid4()), expectedVersion=0)
        self.assertEqual(self.client.post(path, json=body).status_code, 409)
        record = dict(required=["observation", "engagement", "kill", "sample"],
                      observation=dict(mapId="meadow"), engagement=dict(battleId="private"),
                      kill=dict(battleId="private"), sample=dict(materialId="protein-jelly"))
        with connect() as db:
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                       (Jsonb(dict(worldResearchEvidence=dict(slime=record))), self.player))
        response = self.client.post(path, json=body)
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assert_equivalent_response(response.json(), self.client.post(path, json=body).json())
        guild = response.json()["state"]["me"]["worldGuild"]
        self.assertEqual(guild["points"], 1)
        self.assertTrue(guild["research"][0]["reportedAt"])
        use, = guild["research"][0]["processing"]
        self.assertEqual((use["materialId"], use["inputQuantity"]), ("protein-jelly", 2))
        self.assertEqual(use["outputNames"]["en"], "Low-grade Refined Gelatin")
        self.assertEqual(use["cities"], [dict(ko="이슬론", en="Iseulon")])
        self.assertNotIn("private", str(guild))
        duplicate = dict(body, requestId=str(uuid4()), expectedVersion=1)
        self.assertEqual(self.client.post(path, json=duplicate).status_code, 409)

    def test_world_guild_quest(self):
        from psycopg.types.json import Jsonb
        root = self.world_guild_fixture()
        path = root+"main-events/main-trade-route-first-delivery/"
        result = self.client.post(path+"accept", json=dict(npcId="iseulon-registrar", expectedVersion=0))
        self.assertEqual(result.status_code, 200, result.text[:300])
        self.assertEqual(result.json()["state"]["me"]["worldGuild"]["points"], 0)
        with connect() as db:
            db.execute("UPDATE game.players SET data=jsonb_set(data,'{position}',%s) WHERE id=%s",
                       (Jsonb(dict(column=13,row=13)), self.player))
        command = dict(npcId="iseulon-grocer", expectedVersion=1)
        stale = self.client.post(path+"complete", json=dict(command, expectedVersion=0))
        self.assertEqual(stale.status_code, 409)
        from app.domain import raw_stock
        bag = dict(openWorldOnly=True)
        raw_stock.credit(bag, "protein-jelly", 2, raw_stock.PARCEL, "gift")
        batch = bag["rawMaterialBatches"]["protein-jelly"][0]
        batch["protected"] = True
        with connect() as db:
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s", (Jsonb(bag), self.player))
        refused = self.client.post(path+"complete", json=command)
        self.assertEqual(refused.json()["code"], "QUEST_ACTION_REJECTED", refused.text[:250])
        with connect() as db:
            saved = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            self.assertEqual((saved["version"], saved["coins"], saved["materials"]), (1, 400, bag["materials"]))
            raw_stock.credit(bag, "protein-jelly", 2, raw_stock.BATTLE, "hunt")
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s", (Jsonb(bag), self.player))
        for _ in range(2):
            result = self.client.post(path+"complete", json=command)
            self.assertEqual(result.status_code, 200, result.text[:300])
            guild = result.json()["state"]["me"]["worldGuild"]
            self.assertEqual(guild["points"], 2)
            self.assertEqual(len(guild["awards"]), 1)
            self.assertEqual(guild["awards"][0]["activity"], "guildQuest")
            self.assertEqual(guild["awards"][0]["mapId"], "iseulon")

        with connect() as db:
            saved = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            self.assertEqual(saved["rawMaterialBatches"]["protein-jelly"][0], batch)

    def test_zz_city_quests(self):
        root = self.quest_fixture()
        from psycopg.types.json import Jsonb
        dest = dict(column=13,row=13)
        path = root+"main-events/main-trade-route-first-delivery/"
        body = dict(npcId="iseulon-registrar",expectedVersion=0)
        for _ in range(2):
            result = self.client.post(path+"accept",json=body)
            self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.client.get(root+"main-events?includeCapacity=true").json()["acceptedCount"],1)
        complete = dict(npcId="iseulon-grocer",expectedVersion=1)
        self.assertNotEqual(self.client.post(path+"complete",json=complete).status_code,200)
        with connect() as db:
            db.execute("UPDATE game.players SET data=jsonb_set(data,'{position}',%s) WHERE id=%s",(Jsonb(dest),self.player))
        result = self.client.post(path+"complete",json=complete)
        self.assertEqual(result.status_code,200,result.text)
        with connect() as db:
            saved = db.execute("SELECT data FROM game.players WHERE id=%s",(self.player,)).fetchone()["data"]
            self.assertEqual((saved["version"],saved["coins"]),(2,404))

    def test_zz_city_training(self):
        root = self.quest_fixture()
        path = root+"main-events/main-guild-dissection-practice/"
        for i, action in enumerate(("accept", "complete")):
            result = self.client.post(path+action,json=dict(npcId="iseulon-registrar",expectedVersion=i))
            self.assertEqual(result.status_code,200,result.text)
        with connect() as db:
            saved = db.execute("SELECT data FROM game.players WHERE id=%s",(self.player,)).fetchone()["data"]
            self.assertIn("monster-dissection-card",saved["skillCards"])
            self.assertEqual((saved["version"],saved["coins"]),(2,401))

    def test_city_price_workers_add_missing_city_once(self):
        from app import postgres_game_economy as economy

        # 다른 검사의 현재 시각 집계와 분리한 구간에서 운영 역할 권한으로 경쟁시킨다.
        start, _ = economy.window(1600000000)
        cities = {"first"}

        def refresh():
            with worker_connection() as db, db.transaction():
                economy.refresh_prices(db)

        with patch.object(economy, "database_time", return_value=start), \
                patch.object(economy, "registered_cities", return_value=cities):
            refresh()
            cities.add("second")
            with ThreadPoolExecutor(max_workers=2) as pool:
                attempts = [pool.submit(refresh) for _ in range(2)]
                for attempt in attempts:
                    attempt.result()
            with api_connection() as db:
                records = db.execute("""SELECT city_id FROM game.city_price_additions
                    WHERE snapshot_start=%s""", (start,)).fetchall()
                self.assertEqual(records, [{"city_id": "second"}])
                self.assertEqual(economy.quote(db, "second", start)["priceP"], 50)
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    db.execute("DELETE FROM game.city_price_additions WHERE snapshot_start=%s", (start,))

    def test_zz_city_economy(self):
        from app.postgres_game_economy import refresh_prices, rates
        from app.postgres_game_world import initialize
        from psycopg.types.json import Jsonb
        self.assertEqual(rates(dict(a=3,b=1,c=0)), dict(a=30000,b=15000,c=10000))
        guild="/v1/game/guilds/iseulon-guild/"
        pos=dict(column=12,row=13)
        self.client.app.state.fields={"iseulon":dict(facilities=[dict(facilityId="iseulon-guild",entrance=pos)])}
        data=dict(mode="FIELD",name="citizen",achievementSeasonId="initial",version=0,coins=400,
                  attributes=dict(body=1, intellect=1, spirit=1),hp=10,materials=dict(hide=4),skills=dict(literacy=2),position=pos)
        with connect() as db:
            initialize(db,dict(iseulon=dict(mapDefinitionId="iseulon",version=0,status="OPEN",monsters=[])))
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,'iseulon',%s)",(self.player,Jsonb(data)))
        with worker_connection() as db:
            refresh_prices(db)
            refresh_prices(db)
        self.assertEqual(self.client.get(guild+"materials").json()["items"][0]["quantity"],4)
        quote=self.client.get(guild+"material-quote?materialId=hide&quantity=3").json()
        body={k:quote[k] for k in ("materialId","quantity","policyVersion","unitPriceP")}
        body.update(requestId=str(uuid4()),expectedVersion=0)
        self.assertEqual(self.client.post(guild+"material-sales",json=dict(body,unitPriceP=999)).status_code,409)
        sale = self.client.post(guild+"material-sales", json=body)
        self.assertEqual(sale.status_code, 200, sale.text)
        receipt = sale.json()["receipt"]
        self.assertEqual(self.client.get("/v1/game/guild-sales/"+body["requestId"]).json(),receipt)
        self.assertEqual(self.client.post(guild+"material-sales",json=body).json()["receipt"],receipt)
        self.assertEqual(self.client.get(guild+"materials").json()["items"][0]["quantity"],1)
        q=self.client.get(guild+"citizenship-quote").json()
        issue=dict(requestId=str(uuid4()),expectedVersion=1,policyVersion=q["policyVersion"],
                   priceP=q["priceP"],quotedExpiresAt=q["expiresAt"])
        url=guild+"citizenship-purchases"
        self.assertEqual(q["policyVersion"], 4)
        self.assertTrue(25 <= q["priceP"] <= 75)
        # 이전 정책의 미확정 견적은 거절하고 같은 잔액으로 새 견적만 결제한다.
        stale = dict(issue, requestId=str(uuid4()), policyVersion=3, priceP=200)
        self.assertEqual(self.client.post(url, json=stale).status_code, 409)
        self.assertEqual(self.client.post(url,json=dict(issue,quotedExpiresAt=0)).status_code,409)
        result=self.client.post(url,json=issue)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.client.post(url,json=issue).json(),result.json())
        self.assertEqual(self.client.post(url,json=dict(issue,expectedVersion=2,requestId=str(uuid4()))).status_code,409)
        self.assertEqual(result.json()["state"]["me"]["coins"],400+quote["totalPriceP"]-q["priceP"])

        self.client.app.state.fields["iseulon"]["facilities"]=[dict(facilityId="iseulon-bookshop",entrance=pos)]
        shop="/v1/game/bookshops/iseulon-bookshop/"
        cards="/v1/accounts/me/skill-cards"
        catalog=self.client.get(shop+"skill-cards").json()["catalog"]
        spec=next(r for r in catalog if r["cardId"]=="first-aid-card")
        body={key:spec[key] for key in ("cardId","priceP","definitionVersion")}
        body.update(requestId=str(uuid4()),expectedVersion=2)
        purchase=self.client.post(shop+"skill-card-purchases",json=body)
        self.assertEqual(purchase.status_code,200,purchase.text)
        self.assertEqual(self.client.get(cards).json()["cards"][0]["grantsSkill"],"first_aid")
        use=dict(requestId=str(uuid4()),expectedVersion=3)
        learned=self.client.post(cards+"/first-aid-card/use",json=use)
        self.assertEqual(learned.json()["state"]["me"]["skills"]["first_aid"],0)
        self.assertEqual(self.client.post(shop+"skill-card-purchases",json=body).json(),purchase.json())
        self.assertEqual(self.client.get(cards).json()["cards"],[])

    def test_season_hunts(self):
        from app.postgres_game_achievements import settle_battle
        from psycopg.types.json import Jsonb
        self.workshop_player()
        url="/v1/game/substitute-hunts"
        body=dict(requestId=str(uuid4()),expectedVersion=0,encounterId="passive")
        self.assertEqual(self.client.post(url,json=body).status_code,409)
        self.assertIn("scouting",self.client.get("/v1/achievements").json()["skillDefinitions"])
        with connect() as db:
            data=db.execute("SELECT data FROM game.players WHERE id=%s",(self.player,)).fetchone()["data"]
            data.update(fp=200,fpLoginDate=None,fpUpdatedAt=channel_jobs.database_time(db),
                        attributes=dict(body=1, intellect=1, spirit=1))
            battle=dict(id=str(uuid4()),units=[dict(side="enemy",appearance="slime",hp=0)],
                        skillUses={self.player:dict(physical_activity=2)})
            settle_battle(data,self.player,battle,channel_jobs.database_time(db))
            db.execute("UPDATE game.players SET data=%s WHERE id=%s",(Jsonb(data),self.player))
        progress=self.client.get("/v2/players/me/achievements").json()
        self.assertEqual((progress["sp"],progress["cpSeasonal"]),(2,2))
        q=next(q for q in self.client.get(url+"/catalog?policyVersion=2").json()["encounters"] if q["encounterId"]=="passive")
        self.assertTrue(q["available"])
        res=self.client.post(url,json=body)
        self.assertEqual(res.status_code,200,res.text)
        self.assertEqual(res.json()["substituteHunt"]["fpRemaining"],200-q["fpCost"])
        with connect() as db:
            db.execute("DELETE FROM game.commands WHERE player=%s AND request_id=%s",(self.player,body["requestId"]))
        self.assertEqual(res.json(),self.client.post(url,json=body).json())
        self.assertEqual(self.client.get("/v2/players/me/achievements").json(),progress)
        self.assertEqual(self.client.get("/v1/game/state").json()["me"]["coins"],100)

    def prepare_hunt_balance(self):
        from app.postgres_game_achievements import settle_battle
        from psycopg.types.json import Jsonb

        self.workshop_player()
        path = "/v1/game/substitute-hunts"
        body = dict(requestId=str(uuid4()), expectedVersion=0, encounterId="passive")
        legacy = self.client.get(path + "/catalog").json()["encounters"]
        current = self.client.get(path + "/catalog?policyVersion=2").json()["encounters"]
        self.assertEqual(legacy, [entry for entry in current if entry["csp"] > 0])
        for entry in current:
            self.assertEqual(entry["fpCost"], max(1, entry["csp"] * entry["enemyCount"]))
            self.assertEqual(entry["policyVersion"], 2)
        self.assertEqual(self.client.post(path, json=body).json()["code"], "FIRST_HUNT_REQUIRED")
        with connect() as db:
            data = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            now = channel_jobs.database_time(db)
            first = dict(id=str(uuid4()), units=[dict(side="enemy", appearance="slime", hp=0)], skillUses={})
            settle_battle(data, self.player, first, now)
            data.update(attributes=dict(body=1, intellect=1, spirit=1), fp=0, fpLoginDate=None, fpUpdatedAt=now)
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), self.player))
        return path, body, data

    def test_minimum_hunt_replay(self):
        from psycopg.types.json import Jsonb

        path, body, data = self.prepare_hunt_balance()
        with patch("app.postgres_game_combat.loot", return_value=dict(materials=[])) as loot:
            self.assertEqual(self.client.post(path, json=body).json()["code"], "INSUFFICIENT_FP")
            loot.assert_not_called()
            with connect() as db:
                data["fp"] = 1
                db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), self.player))
            response = self.client.post(path, json=body)
            self.assertEqual(response.status_code, 200, response.text[:200])
            result = response.json()["substituteHunt"]
            self.assertEqual((result["fpConsumed"], result["fpRemaining"], result["materials"]), (1, 0, []))
            with connect() as db:
                db.execute("DELETE FROM game.commands WHERE player=%s AND request_id=%s", (self.player, body["requestId"]))
            self.assertEqual(self.client.post(path, json=body).json(), response.json())
            self.assertEqual(self.client.post(path, json=dict(body, encounterId="aggro")).status_code, 409)
            loot.assert_called_once()
        self.assertEqual(self.client.get(path + "/catalog").json()["fp"], 0)

    def test_concurrent_hunt_replay(self):
        from threading import Barrier
        from psycopg.types.json import Jsonb

        path, body, data = self.prepare_hunt_balance()
        data["fp"] = 2
        with connect() as db:
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), self.player))
        start = Barrier(2)

        def send_hunt_request():
            start.wait(timeout=5)
            return self.client.post(path, json=body)

        with patch("app.postgres_game_combat.loot", return_value=dict(materials=[dict(materialId="hide", quantity=2)])) as loot:
            with ThreadPoolExecutor(max_workers=2) as pool:
                requests = [pool.submit(send_hunt_request) for _ in range(2)]
                first, second = [request.result(timeout=15) for request in requests]
            self.assertEqual(first.status_code, 200, first.text[:200])
            self.assertEqual(second.json(), first.json())
            loot.assert_called_once()
            self.assertEqual(self.client.post(path, json=dict(body, requestId=str(uuid4()), expectedVersion=1)).status_code, 200)
            self.assertEqual(loot.call_count, 2)
        with connect() as db:
            saved = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
        self.assertEqual((saved["fp"], saved["materials"]["hide"]), (0, 12))

    def test_legacy_hunt_replay(self):
        from app.postgres_game_hunting import quote

        path, body, _ = self.prepare_hunt_balance()
        # 구판에서 결제된 요청만 재현하고 재전송 시에는 새 비용 정책을 사용한다.
        legacy = dict(quote(body["encounterId"]), policyVersion=1, fpCost=0)
        with patch("app.postgres_game_hunting.quote", return_value=legacy), patch(
            "app.postgres_game_combat.loot", return_value=dict(materials=[dict(materialId="hide", quantity=2)])
        ):
            original = self.client.post(path, json=body)
            self.assertEqual(original.status_code, 200, original.text[:200])
        with connect() as db:
            db.execute("DELETE FROM game.commands WHERE player=%s AND request_id=%s", (self.player, body["requestId"]))
            saved = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
        with patch("app.postgres_game_combat.loot") as loot:
            self.assertEqual(self.client.post(path, json=body).json(), original.json())
            loot.assert_not_called()
        with connect() as db:
            after = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
        self.assertEqual(saved, after)
        self.assertEqual((after["fp"], after["materials"]["hide"]), (0, 10))

    def test_direct_messages(self):
        self.workshop_player()
        a=self.player
        a_headers=dict(self.client.headers)
        creds=dict(login_name=uuid4().hex,password=uuid4().hex)
        with connect() as db:
            b=create_account(db,**creds)
        self.player=b
        self.workshop_player()
        self.player=a
        root="/v1/direct-messages/"
        def send():
            rid=self.client.get(root+"request-id").json()["requestId"]
            body=dict(requestId=rid,recipientId=b,text="반가워요")
            response=self.client.post(root+"messages",json=body)
            self.assertEqual(response.json(),self.client.post(root+"messages",json=body).json())
            return response
        message=send()
        self.assertEqual(message.status_code,200,message.text)
        mid=message.json()["messageId"]
        self.assertEqual(self.client.post(root+"acknowledgements",json=dict(messageIds=[mid])).json()["messageIds"],[])
        self.credentials=creds
        self.login()
        self.assertEqual(self.client.get(root+"notifications").json()["count"],1)
        self.assertEqual(self.client.get(root+"conversations").json()["entries"][0]["playerId"],a)
        self.assertIn("반가워요",self.client.get(root+"conversations/"+a+"/messages").text)
        self.assertEqual(self.client.post(root+"acknowledgements",json=dict(messageIds=[mid])).json()["messageIds"],[mid])
        self.assertEqual(self.client.get(root+"notifications").json()["count"],0)
        self.client.put(root+"blocks/"+a,json=dict(blocked=True)).raise_for_status()
        self.client.headers.update(a_headers)
        self.assertGreaterEqual(send().status_code,400)
        from app.postgres_game_messages import prune_expired_direct_messages
        with worker_connection() as db:
            with db.transaction():
                self.assertEqual(prune_expired_direct_messages(db)["messages"],0)

    def test_parcel_mailbox(self):
        from app.postgres_game_parcels import expire
        from psycopg.types.json import Jsonb
        self.workshop_player()
        base="/v2/accounts/me/parcels"
        for path in ("/v2/players/me/world-series/access","/v2/players/me/costumes","/v1/costumes","/v2/costumes"):
            self.assertEqual(self.client.get(path).status_code,403)
        with connect() as db:
            now=channel_jobs.database_time(db)
            def send(owner, items, end):
                key=str(uuid4())
                db.execute("""INSERT INTO game.system_parcels
                    (id,source_key,player_id,owner_id,content_hash,attachments,sent_at,expires_at,status)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'STORED')""",
                    (key,key,self.player,owner,'1'*64,Jsonb(items),now-120,end))
                return key
            money=dict(kind="money",amountP=5)
            foreign=send(uuid4().hex,[money],now+80)
            expired=send(self.player,[money],now-1)
            ended=send(self.player,[money],now+80)
            db.execute("""INSERT INTO game.world_seasons VALUES ('mail','old',10,100,1,1970,1)
                          ON CONFLICT DO NOTHING""")
            db.execute("UPDATE game.system_parcels SET attachment_scopes=%s WHERE id=%s",
                       (Jsonb([dict(scope="season",worldId="mail",seasonId="old",playerId=None)]),ended))
        with worker_connection() as worker:
            self.assertGreaterEqual(expire(worker),2)
        with connect() as db:
            self.assertEqual(db.execute("SELECT status FROM game.system_parcels WHERE id=%s",(ended,)).fetchone()["status"],"EXPIRED")
            expired=send(self.player,[money],now-1)
            blocked=send(self.player,[money,dict(kind="costume",costumeId="default")],now+80)
            good=send(self.player,[money,dict(kind="item",category="material",itemId="hide",quantity=1),
                dict(kind="item",category="equipment",itemId="training-longsword",quantity=1)],now+80)
        self.assertEqual(self.client.get(base+"/notice").json()["pendingCount"],2)
        rows=self.client.get(base+"?includeNames=true").json()["entries"]
        self.assertEqual({row["parcelId"] for row in rows},{good,blocked})
        def claim(key):
            return self.client.post(base+"/"+key+"/claim",json=dict(expectedVersion=0))
        self.assertEqual(claim(foreign).status_code,404)
        self.assertEqual(claim(expired).status_code,409)
        self.assertEqual(claim(blocked).status_code,403)
        first=claim(good)
        self.assertEqual(first.status_code,200,first.text)
        self.assertEqual(first.json()["state"]["me"]["coins"],105)
        self.assertEqual(claim(good).json()["receipt"],first.json()["receipt"])
        with worker_connection() as db:
            self.assertGreaterEqual(expire(db),1)
        with connect() as db:
            self.assertEqual(db.execute("SELECT attachments FROM game.system_parcels WHERE id=%s",(expired,)).fetchone()["attachments"],[])
            self.assertEqual(db.execute("SELECT count(*) AS n FROM game.equipment_instances WHERE owner_player_id=%s",(self.player,)).fetchone()["n"],1)
        self.assertEqual(self.client.get("/v1/game/parcels/notice").json()["pendingCount"],1)

    def test_locked_worlds(self):
        from app.map_asset_source import MAP_ASSET_ROOT_DIRECTORY
        from app.postgres_game_world import initialize, load_worlds
        if not MAP_ASSET_ROOT_DIRECTORY.is_dir():
            self.skipTest("공개 맵 에셋이 설치되지 않았습니다.")
        worlds = load_worlds()
        self.assertTrue(worlds["meadow"]["monsters"])
        self.assertFalse(worlds["iseulon"]["monsters"])
        # 먼저 실행한 스토리 검사에서 이미 연 채널과 무관하게 최초 생성과 재실행을 비교한다.
        with connect() as admin:
            admin.autocommit = True
            admin.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(LOCKED_WORLDS_DB)))
        self.enterContext(patch.dict(os.environ, DB_NAME=LOCKED_WORLDS_DB))
        migrate()
        with connect() as db:
            self.assertEqual(initialize(db, worlds), len(worlds))
            self.assertEqual(initialize(db, worlds), 0)
            self.assertEqual(db.execute("SELECT data FROM game.channels WHERE id='meadow'").fetchone()["data"],
                             worlds["meadow"])

    def test_move_and_stream(self):
        from app.postgres_game_world import initialize
        from app.postgres_game_field import tick_field
        from psycopg.types.json import Jsonb
        from starlette.websockets import WebSocketDisconnect
        import time

        name = "field-" + uuid4().hex
        pos = dict(column=1, row=1)
        target = dict(column=2, row=1)
        field = dict(name=name, terrain=dict(columns=4, rows=4), cells={(1, 1), (2, 1), (3, 1)},
                     tiles=["dddd"]*4, codes={"d": "dew"}, edges=set(), costVersion=1,
                     costs={"dew": dict(baseCost=1, extraChanceBasisPoints=0, extraCost=0)},
                     sizes={"m": "small"}, spawn=dict(startPoint=dict(column=0, row=0), safeRadius=0))
        self.client.app.state.fields[name] = field
        monster = dict(id="m", position=target, state="AVAILABLE",
                       movement=dict(origin=target, turn=0, nextAt=1, mode="ROAM", interval=20, radius=1))
        data = dict(mode="FIELD", name="visitor", achievementSeasonId="first", version=0, fp=10,
                    fpUpdatedAt=time.time(), fpLoginDate=None, position=pos)
        with connect() as db:
            initialize(db, {name: dict(mapDefinitionId=name, version=0, status="OPEN", monsters=[monster])})
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)", (self.player, name, Jsonb(data)))

        def ticket():
            return self.client.post("/v1/realtime/tickets").json()["ticket"]

        secret = ticket()
        hello = dict(ticket=secret, protocolVersion=2)
        path = "/v1/game/moves"
        move = dict(expectedVersion=0, requestId=str(uuid4()), position=target)
        # 영수증을 쓴 뒤 이벤트 기록에 실패해도 동일 요청으로 처음부터 재시도할 수 있어야 한다.
        with patch("app.application.field_move.append_state", side_effect=RuntimeError("event write failed")):
            with self.assertRaisesRegex(RuntimeError, "event write failed"):
                self.client.post(path, json=move)
        with connect() as db:
            saved = db.execute("SELECT head,data FROM game.players WHERE id=%s", (self.player,)).fetchone()
            self.assertEqual((saved["head"], saved["data"]["version"], saved["data"]["fp"]), (0, 0, 10))
            self.assertEqual(saved["data"]["position"], pos)
            self.assertIsNone(db.execute(
                "SELECT 1 FROM game.commands WHERE player=%s AND request_id=%s",
                (self.player, move["requestId"]),
            ).fetchone())
        with self.client.websocket_connect("/v1/realtime") as ws:
            ws.send_json(hello)
            initial = ws.receive_json()["state"]
            self.assertEqual(initial["cursor"], 0)
            ws.send_json({"type":"activity"})
            self.assertEqual(ws.receive_json()["type"],"heartbeat")
            with connect() as db:
                row = db.execute("SELECT seen,data FROM game.players WHERE id=%s",(self.player,)).fetchone()
                self.assertEqual(row["data"]["lastUserActivityAt"],row["seen"])
            self.assertEqual(self.client.post(path, json=dict(move, position=dict(column=0, row=1))).status_code, 409)
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda _: self.client.post(path, json=move).json(), range(2)))
            self.assertEqual(results[0], results[1])
            self.assertEqual(results[0]["cursor"], 1)
            self.assertEqual(self.client.post(path, json=dict(move, position=pos)).status_code, 409)
            self.assertEqual(self.client.post(path, json=dict(move, requestId=str(uuid4()))).status_code, 409)
            frame = ws.receive_json()
            self.assertEqual(frame["type"], "state")
            self.assertEqual(frame["state"]["me"]["fp"], 9)
            self.assertEqual(frame["state"]["me"]["position"], target)
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/v1/realtime") as ws:
                ws.send_json(hello)
                ws.receive_json()
        resume = {key: initial[key] for key in ("epoch", "cursor", "generation")}
        with self.client.websocket_connect("/v1/realtime") as ws:
            ws.send_json(dict(hello, ticket=ticket(), resume=resume))
            self.assertEqual(ws.receive_json()["type"], "resumed")
            self.assertEqual(ws.receive_json(), frame)
            with worker_connection() as worker:
                self.assertTrue(tick_field(worker, name, field))
                self.assertFalse(tick_field(worker, name, field))
            changed = ws.receive_json()
            self.assertEqual(changed["state"]["monsters"][0]["position"], dict(column=3, row=1))
            self.login()
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()
        with self.client.websocket_connect("/v1/realtime") as ws:
            ws.send_json(dict(hello, ticket=ticket(), resume=resume))
            self.assertEqual(ws.receive_json()["type"], "snapshot")
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/v1/realtime", headers={"origin": "https://untrusted.invalid"}):
                self.fail("허용되지 않은 출처")
        expired = ticket()
        with connect() as db:
            db.execute("UPDATE game.tickets SET expires=0 WHERE player=%s", (self.player,))
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/v1/realtime") as ws:
                ws.send_json(dict(hello, ticket=expired))
                ws.receive_json()

    def attach_loan(self):
        from psycopg.types.json import Jsonb
        loan = str(uuid4())
        loadout = dict(version=1,slots=dict(main_hand=dict(currentDurability=1,attackFlat=5)))
        source = dict(name="helper",attributes=dict(body=1),skills={},equipmentLoadout=loadout,
                      partyGrowthSnapshot=dict(version=1,totalCP=0))
        health = dict(hp=8,hpFractionHundredths=25,healthPrecisionPolicyVersion=1,attributes=dict(body=1),
                      mode="FIELD",version=0,battleId=None)
        with connect() as db:
            db.execute("""INSERT INTO game.player_loans(id,source_player_id,owner_account_id,borrower_account_id,
                request_id,started_at,expires_at,snapshot,health_state,equipment_state)
                VALUES (%s,'supporter','supporter',%s,%s,1,4102444800,%s,%s,%s)""",
                (loan,self.player,str(uuid4()),Jsonb(source),Jsonb(health),Jsonb(loadout)))
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                       (Jsonb(dict(borrowedPartyLoanIds=[loan])),self.player))
        return loan

    def test_loan_logout_recovery(self):
        from psycopg.types.json import Jsonb
        self.workshop_player()
        lid = self.attach_loan()
        def gap(minutes):
            with connect() as db:
                db.execute("""UPDATE game.players SET data=jsonb_set(data,'{communityLoanSeenAt}',
                   to_jsonb(extract(epoch FROM clock_timestamp())-30-%s)) WHERE id=%s""",(minutes*60,self.player))
            return self.client.get("/v2/players/me/loans").json()["entries"][0]
        with connect() as db:
            db.execute("""UPDATE game.player_loans SET health_state=health_state||%s WHERE id=%s""",
                       (Jsonb(dict(hp=0,hpFractionHundredths=0,healthRecoveryPending=True)),lid))
        self.assertTrue(gap(4)["healthRecoveryPending"])
        self.assertFalse(gap(1)["healthRecoveryPending"])
        self.assertEqual(self.client.get("/v2/players/me/loans").json()["entries"][0]["hp"],5)
        self.assertEqual(gap(100)["hp"],10)

    def test_party_rewards(self):
        from app.postgres_game_rewards import distribute,reward_snapshot
        from app.postgres_worker import expire_rewards
        from psycopg.types.json import Jsonb
        self.workshop_player()
        creds = dict(login_name=uuid4().hex,password=uuid4().hex)
        bid = str(uuid4())
        lids = sorted([str(uuid4()),str(uuid4())])
        with connect() as db:
            other = create_account(db,**creds)
            db.execute("INSERT INTO game.players(id,channel,data) SELECT %s,channel,data FROM game.players WHERE id=%s",
                       (other,self.player))
            for lid,source,owner,snap in [(lids[0],other,other,{}),(lids[1],"guild:novice",None,
                    dict(guildSource=dict(candidateId="guild:novice",guildId="iseulon")))]:
                db.execute("""INSERT INTO game.player_loans(id,source_player_id,owner_account_id,borrower_account_id,
                    request_id,started_at,expires_at,snapshot,health_state) VALUES (%s,%s,%s,%s,%s,1,2,%s,%s)""",
                    (lid,source,owner,self.player,str(uuid4()),Jsonb(snap),Jsonb(dict(battleId=bid))))
            loans=db.execute("SELECT * FROM game.player_loans WHERE id=ANY(%s)",(lids,)).fetchall()
            battle=dict(id=bid,participants=[self.player],units=[dict(id=self.player,name="leader",side="ally")]+
                [dict(id="loan:"+lid,name="support",side="ally") for lid in lids])
            battle["partyRewardSnapshot"]=reward_snapshot(battle,loans).model_dump(mode="json")
            db.execute("INSERT INTO game.battles(id,channel,data) VALUES (%s,'sample',%s)",(bid,Jsonb(battle)))
        for rolls in ([0,1,2,9],[]):
            result=dict(materials=[dict(materialId="timber",quantity=4)])
            with api_connection() as db, patch("app.application.party_rewards.randbelow",side_effect=rolls):
                distribute(db, dict(data={}), battle, result)
            self.assertEqual(result["materials"],[dict(materialId="timber",quantity=2)])
            self.assertNotIn(other,str(result))
            self.assertEqual(result["rewardDistribution"]["materials"][0]["mineQuantity"],2)
        root="/v1/accounts/me/rewards"
        with connect() as db:
            row=db.execute("SELECT materials FROM game.guild_support_rewards WHERE battle_id=%s",(bid,)).fetchone()
            self.assertEqual(row["materials"],[dict(materialId="timber",quantity=1)])
            rid=db.execute("SELECT id FROM game.account_rewards WHERE owner_id=%s",(other,)).fetchone()["id"]
        claim=root+"/"+rid+"/claim"
        self.assertEqual(self.client.post(claim).status_code,404)
        self.credentials=creds
        self.login()
        self.assertEqual(len(self.client.get(root).json()["entries"]),1)
        with ThreadPoolExecutor(2) as pool:
            receipts=list(pool.map(lambda _:self.client.post(claim).json(),range(2)))
        self.assertEqual(receipts[0]["status"],"CLAIMED")
        self.assertEqual(receipts[0],receipts[1])
        self.assertEqual(self.client.post(root+"/claim-all").json()["claimedCount"],0)
        with connect() as db:
            self.assertEqual(db.execute("SELECT data FROM game.players WHERE id=%s",(other,)).fetchone()["data"]["materials"]["timber"],1)
            db.execute("""INSERT INTO game.account_rewards(id,owner_id,source_key,content_hash,materials,stored_at,expires_at,status)
                VALUES ('expired',%s,'expired','hash','[]',1,2,'STORED')""",(other,))
        with worker_connection() as db:
            expire_rewards(db)
        with connect() as db:
            self.assertEqual(db.execute("SELECT status,materials FROM game.account_rewards WHERE id='expired'").fetchone(),
                             dict(status="EXPIRED",materials=None))

    def test_inactive_contract(self):
        from app.postgres_game_loan_presence import release_inactive
        self.workshop_player()
        loan = self.attach_loan()
        with worker_connection() as worker, worker.transaction():
            self.assertEqual(release_inactive(worker),0)
        self.assertEqual(self.client.get("/v1/game/state").json()["me"]["borrowedPartyLoanIds"],[loan])
        with connect() as db:
            db.execute("""UPDATE game.players SET data=jsonb_set(data,'{communityLoanSeenAt}','100')
                WHERE id=%s""",(self.player,))
        with worker_connection() as worker, worker.transaction():
            self.assertEqual(release_inactive(worker),1)
            self.assertEqual(release_inactive(worker),0)
        with connect() as db:
            row=db.execute("""SELECT l.expires_at,r.original_expires_at,r.reason FROM game.player_loans l
                JOIN game.party_loan_releases r ON l.id=r.loan_id WHERE l.id=%s""",(loan,)).fetchone()
            self.assertEqual(row,dict(expires_at=86530,original_expires_at=4102444800,reason="LEADER_OFFLINE"))
        me=self.client.get("/v1/game/state").json()["me"]
        self.assertEqual(me["borrowedPartyLoanIds"],[])
        self.assertEqual(me["lastPartyDisband"]["reason"],"LEADER_OFFLINE")

    def open_borrowed_combat(self, supporter=None, mage=False, auto=False, variant=None, terrain=False):
        from psycopg.types.json import Jsonb
        self.workshop_player()
        loan=self.attach_loan()
        cells=[dict(column=x,row=0) for x in range(3)]
        board=dict(columns=3,rows=1,blocked=[],elevations=[[0,0,0]],allySpawns=cells[:2],enemySpawns=cells[2:])
        if terrain:
            from app.postgres_game_movement import surface
            board.update(columns=5,rows=2, **surface(dict(terrain=["ppppu","ppppp"],elevations=["00000","00000"])))
            cells[1]=dict(column=0,row=1)
            board["allySpawns"]=cells[:2]
            cells[2]=dict(column=4,row=0)
            board["enemySpawns"]=cells[2:]
        with connect() as db:
            if supporter:
                db.execute("UPDATE game.player_loans SET owner_account_id=%s,source_player_id=%s WHERE id=%s",
                           (supporter,supporter,loan))
            channel=db.execute("SELECT channel FROM game.players WHERE id=%s",(self.player,)).fetchone()["channel"]
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                       (Jsonb(dict(position=dict(column=1,row=0), attributes=dict(body=1,intellect=1,spirit=1))),self.player))
            monster=dict(id="m",monsterInstanceId=str(uuid4()),state="AVAILABLE",position=dict(column=2,row=0))
            db.execute("UPDATE game.channels SET data=data||%s WHERE id=%s",(Jsonb(dict(monsters=[monster])),channel))
        self.client.app.state.fields[channel]=dict(name=channel,spawn=dict(startPoint=cells[0],safeRadius=0),
            arenas=["sample"],slots={"m":dict(encounter=dict(speciesId="blob",enemyCount=1),group=dict(respawnSeconds=30))},
            species={"blob":dict(body=1,supportLevel=0,attackPercent=100,hp=10,defense=1,range=[1,1])},
            drops={"blob":dict(coins=1,materials=[dict(materialId="timber",chanceBasisPoints=10000,
                    minimum=2,maximum=2)] if supporter else [])})
        if variant:
            from app.postgres_game_monsters import profiles
            field=self.client.app.state.fields[channel]
            field["species"]["giant"]=profiles()[2]["giant"]
            field["drops"]["giant"]=field["drops"]["blob"]
            field["slots"]["m"]["encounter"].update(speciesId="giant",skillVariantId=variant)
        if mage:
            with connect() as db:
                db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                           (Jsonb(dict(skills=dict(fire_magic=1,physical_activity=6 if auto else 2))),self.player))
            url="/v1/game/battle/loadout"
            body=dict(requestId=str(uuid4()),expectedVersion=0,skillIds=["fire_magic"])
            for ids in (["ice_magic"],["fire_magic"]*2):
                self.assertEqual(self.client.post(url,json=dict(body,skillIds=ids)).status_code,409)
            response=self.client.post(url,json=body)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json(),self.client.post(url,json=body).json())
        if auto:
            pattern_url="/v1/game/battle/automatic-pattern"
            end=dict(condition="ALWAYS",action="END_TURN")
            cast=dict(condition="SELF_HP",hpPercent=40,action="SKILL",actionId="fire_bolt")
            body=dict(requestId=str(uuid4()),expectedVersion=1,pattern=dict(version=1,rules=[cast,end]))
            for rules in ([cast],[end]*11,[dict(cast,hpPercent=0),end],[dict(end,actionId="fire_bolt")]):
                bad=dict(body,pattern=dict(version=1,rules=rules))
                self.assertIn(self.client.post(pattern_url,json=bad).status_code,(400,422))
            bad=dict(body,pattern=dict(version=1,rules=[dict(cast,actionId="fire_lance"),end]))
            self.assertEqual(self.client.post(pattern_url,json=bad).status_code,409)
            saved=self.client.post(pattern_url,json=body)
            self.assertEqual(saved.status_code,200,saved.text)
            self.assertEqual(self.client.post(pattern_url,json=body).json(),saved.json())
        cmd=dict(requestId=str(uuid4()),expectedVersion=int(mage)+int(auto),monsterId="m")
        reserve="/v1/game/encounters/reserve"
        with patch("app.postgres_game_combat.arena",return_value=dict(board,allySpawns=cells[:1])):
            self.assertEqual(self.client.post(reserve,json=cmd).status_code,409)
        with patch("app.postgres_game_combat.arena",return_value=board), patch(
                "app.postgres_game_support.select_battle_positions",return_value=dict(ally=cells[:2],enemy=cells[2:])):
            opened=self.client.post(reserve,json=cmd)
            self.assertEqual(opened.status_code,200,opened.text)
        return loan,opened.json()["battleId"]

    def test_resume_with_legacy_battle_frame(self):
        _, bid = self.open_borrowed_combat(terrain=True)
        initial = self.client.get("/v1/game/state").json()
        resume = {key: initial[key] for key in ("epoch", "cursor", "generation")}
        resume["cursor"] -= 1
        with connect() as db:
            db.execute("""UPDATE game.events SET payload=payload #- '{battle,field}' #- '{battle,log}'
                          WHERE player=%s AND epoch=%s AND seq=%s""",
                       (self.player, initial["epoch"], initial["cursor"]))
        move = dict(type="MOVE", battleId=bid, turnId=1, endTurn=False, position=dict(column=2, row=0))
        response = self.client.post("/v1/game/battle/commands", json=dict(
            requestId=str(uuid4()), expectedVersion=0, action=move))
        self.assertEqual(response.status_code, 200, response.text)
        expected = self.client.get("/v1/game/state").json()["battle"]
        self.assertEqual(expected["log"][-1]["action"], "MOVE")
        self.assertTrue(expected["moved"])
        self.assertEqual(expected["index"], 0)
        ticket = self.client.post("/v1/realtime/tickets").json()["ticket"]
        with self.client.websocket_connect("/v1/realtime") as ws:
            ws.send_json(dict(ticket=ticket, protocolVersion=2, resume=resume))
            frame = ws.receive_json()
            self.assertEqual(frame["type"], "snapshot")
            self.assertEqual(frame["state"]["battle"], expected)

    def test_battle_movement_replay(self):
        _,bid=self.open_borrowed_combat(terrain=True)
        state=lambda:self.client.get("/v1/game/state").json()["battle"]
        self.assertNotIn("movementRandom",state())
        dest=dict(column=2,row=0)
        self.assertIn(dest,[o["position"] for o in state()["movementOptions"]])
        action=dict(type="MOVE",battleId=bid,turnId=1,endTurn=False,position=dest)
        body=dict(requestId=str(uuid4()),expectedVersion=0,action=action)
        path="/v1/game/battle/commands"
        result=self.client.post(path,json=body)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json(),self.client.post(path,json=body).json())
        battle=state()
        self.assertEqual((battle["version"],battle["units"][0]["ap"]),(1,1))
        self.assertEqual(len(battle["lastMovement"]["movementCharges"]),2)
        self.assertEqual(self.client.get("/v1/game/state").json()["me"]["fp"], -1)
        self.assertNotIn("movementRandom",battle)

    def test_monster_variant_replay(self):
        _,bid=self.open_borrowed_combat(variant="giant-ember-reader")
        state=lambda:self.client.get("/v1/game/state").json()["battle"]
        enemy=state()["units"][-1]
        self.assertEqual((enemy["monsterVariantId"],enemy["maxAp"]),("giant-ember-reader",13))
        self.assertNotIn("learnedSkills",enemy)
        path="/v1/game/battle/commands"
        body=dict(requestId=str(uuid4()),expectedVersion=0,
                  action=dict(type="END_TURN",turnId=1,battleId=bid))
        with patch("app.postgres_game_tactics.roll_attack_damage",return_value=1), patch(
                "app.postgres_game_combat.roll_attack_damage",return_value=1):
            result=self.client.post(path,json=body)
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(self.client.post(path,json=body).json(),result.json())
        battle=state()
        self.assertEqual((battle["turnId"],battle["version"]),(2,1))
        self.assertLess(battle["units"][-1]["ap"],13)
        with connect() as db:
            stored=db.execute("SELECT data FROM game.battles WHERE id=%s",(bid,)).fetchone()["data"]
        self.assertIn("fire_burst",stored["units"][-1]["battleSkillActions"])

    def enable_auto(self, supporter=None):
        from app.postgres_game_stream import consume, delivery
        _,bid=self.open_borrowed_combat(supporter,mage=True,auto=True)
        path="/v1/game/battle/commands"
        action=dict(type="AUTO_PLAY",battleId=bid,turnId=1,enabled=True)
        body=dict(requestId=str(uuid4()),expectedVersion=0,action=action)
        self.assertEqual(self.client.post(path,json=body).status_code,409)
        grant=consume(self.client.post("/v1/realtime/tickets").json()["ticket"])
        delivery(grant,None,None)
        response=self.client.post(path,json=body)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json(),self.client.post(path,json=body).json())
        return grant,bid

    def due_auto(self,bid):
        with connect() as db:
            db.execute("""UPDATE game.battles SET data=jsonb_set(data,'{autoPlay,nextAt}','0')
                WHERE id=%s""",(bid,))

    def test_worker_can_project_arrival_reward_without_payment_writes(self):
        from app import arrival_payment
        with worker_connection() as db:
            self.assertIsNone(db.execute(arrival_payment.ROW, (self.player, *arrival_payment.KEY)).fetchone())
            for privilege in ("INSERT", "UPDATE"):
                allowed = db.execute(
                    "SELECT has_any_column_privilege('game.story_reward_payments', %s) AS allowed",
                    (privilege,),
                ).fetchone()
                self.assertFalse(allowed["allowed"])
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                db.execute("DELETE FROM game.story_reward_payments WHERE false")

    def test_season_battle_rolls_back_and_resumes_without_connection(self):
        from app.application import season_battles
        from app.postgres_game_world import initialize
        from psycopg.types.json import Jsonb

        _, bid = self.open_borrowed_combat(mage=True, auto=True)
        fields = self.client.app.state.fields
        scope = dict(worldId="sample", worldSeasonId="first", worldSeasonStartsAt=313200,
                     worldSeasonPolicyVersion=1, openWorldOnly=True, playMode="WORLD_STORY")
        with connect() as db:
            original = db.execute("SELECT channel FROM game.players WHERE id=%s", (self.player,)).fetchone()["channel"]
            world = db.execute("SELECT data FROM game.channels WHERE id=%s", (original,)).fetchone()["data"]
            channel = "ow:sample:first:" + original
            initialize(db, {channel: world})
            db.execute("UPDATE game.players SET channel=%s,data=data||%s WHERE id=%s",
                       (channel, Jsonb(scope), self.player))
            db.execute("""INSERT INTO game.story_characters(owner_id,season_id,player_id)
                          SELECT id,'@world',id FROM game.players WHERE channel=%s""", (channel,))
            db.execute("UPDATE game.battles SET channel=%s,data=data||%s WHERE id=%s",
                       (channel, Jsonb(dict(channel=channel)), bid))
            from app.postgres_game_inventory import entry
            weapon = self.equipped_weapon(db, bid)
            equipped = dict(version=1, slots=dict(main_hand=entry(weapon)))
            db.execute("UPDATE game.battles SET data=jsonb_set(data,'{units,0,equipment}',%s) WHERE id=%s",
                       (Jsonb(equipped), bid))
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                       (Jsonb(dict(equipmentLoadout=equipped)), self.player))

        def read_battle():
            with connect() as db:
                return db.execute("SELECT data FROM game.battles WHERE id=%s", (bid,)).fetchone()["data"]

        before = read_battle()
        self.assertNotIn("autoPlay", before)
        from app.domain import world_season
        end = world_season.schedule(scope)["endsAt"]
        with worker_connection() as db:
            row = next(r for r in season_battles.pending(db, end) if r["id"] == bid)
            with connect() as busy, db.transaction():
                busy.execute("SELECT id FROM game.battles WHERE id=%s FOR UPDATE", (bid,))
                self.assertFalse(season_battles.advance(db, fields, row))
                current = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
                self.assertNotIn("worldBattleHold", current)
            missing = str(uuid4())
            with connect() as admin:
                admin.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                              (Jsonb(dict(battleId=missing)), self.player))
            for elapsed in (600, 86400):
                now = end + elapsed
                missing_row = next(r for r in season_battles.pending(db, now) if r["id"] == missing)
                with patch.object(season_battles, "database_time", return_value=now), self.assertLogs(level="ERROR"), db.transaction():
                    self.assertFalse(season_battles.advance(db, fields, missing_row))
                current = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
                review = current["worldBattleHold"]
                self.assertEqual((review["reason"], review["operatorReviewAt"]), ("BATTLE_RECORD_MISMATCH", end+600))
                self.assertEqual(review["nextReviewAt"], end + (1 + elapsed//86400)*86400)
                self.assertNotIn(missing, [item["id"] for item in season_battles.pending(db, now+1)])
                self.assertEqual(read_battle(), before)
            with connect() as admin:
                admin.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                              (Jsonb(dict(battleId=bid)), self.player))
                admin.execute("UPDATE game.battles SET channel=%s WHERE id=%s", (original, bid))
            now = end + 2*86400
            with patch.object(season_battles, "database_time", return_value=now), self.assertLogs(level="ERROR"), db.transaction():
                self.assertFalse(season_battles.advance(db, fields, row))
            current = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            self.assertEqual(current["worldBattleHold"]["battleId"], bid)
            self.assertEqual(current["worldBattleHold"]["nextReviewAt"], end + 3*86400)
            self.assertEqual(read_battle(), before)
            with connect() as admin:
                admin.execute("UPDATE game.battles SET channel=%s WHERE id=%s", (channel, bid))
        with worker_connection() as db:
            row = next(r for r in season_battles.pending(db, 20000000) if r["id"] == bid)
            with patch.object(season_battles, "save_progress", side_effect=RuntimeError("rollback")), \
                    self.assertRaises(RuntimeError), db.transaction():
                season_battles.advance(db, fields, row)
            self.assertEqual(read_battle(), before)
            # 필드가 누락된 한 전투만 보류하고 새 연결에서 원래 턴을 다시 처리한다.
            with self.assertLogs(level="ERROR"), db.transaction():
                self.assertFalse(season_battles.advance(db, {}, row))
            self.assertEqual(read_battle(), before)
            with connect() as admin:
                data = admin.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
                self.assertIsNone(admin.execute("SELECT 1 FROM game.world_equipment_use WHERE battle_id=%s",
                                                (bid,)).fetchone())
                hold = data["worldBattleHold"]
                self.assertEqual(hold["battleId"], bid)
                self.assertEqual(hold["operatorReviewAt"], hold["since"] + 600)
                self.assertGreater(hold["nextReviewAt"], hold["checkedAt"])
            with db.transaction():
                self.assertFalse(season_battles.advance(db, fields, row))
        with worker_connection() as db, patch.object(season_battles, "database_time", return_value=hold["retryAt"]):
            with patch("app.postgres_game_tactics.roll_attack_damage", return_value=10):
                with db.transaction():
                    self.assertTrue(season_battles.advance(db, fields, row))
                with db.transaction():
                    self.assertFalse(season_battles.advance(db, fields, row))
        saved = read_battle()
        self.assertEqual(saved["result"], "WIN")
        self.assertEqual(len(saved["worldClosingActions"]), 1)
        with connect() as db:
            self.assertEqual(db.execute("SELECT count(*) AS n FROM game.rewards WHERE battle=%s",
                                        (bid,)).fetchone()["n"], 1)
            data = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            evidence = db.execute(
                "SELECT player_id FROM game.world_season_evidence WHERE goal='victories' AND source_id=%s",
                (bid,)).fetchall()
            self.assertEqual(evidence, [dict(player_id=self.player)])
            usage, = db.execute("SELECT * FROM game.world_equipment_use WHERE battle_id=%s", (bid,)).fetchall()
            self.assertFalse(usage["needs_review"])
            self.assertEqual(usage["player_id"], self.player)
            self.assertEqual(usage["used_items"], [dict(instanceId=weapon["id"], definitionId="weapon",
                                                        slot="main_hand", stateVersion=1)])
            self.assertNotIn("worldBattleHold", data)

    def test_worker_auto(self):
        from app.postgres_game_auto import tick_auto
        grant,bid=self.enable_auto()
        fields=self.client.app.state.fields
        state=lambda:self.client.get("/v1/game/state").json()["battle"]
        self.assertTrue(state()["units"][0]["automaticPlay"])
        path="/v1/game/battle/commands"
        action=dict(type="END_TURN",battleId=bid,turnId=1)
        body=dict(requestId=str(uuid4()),expectedVersion=1,action=action)
        self.assertEqual(self.client.post(path,json=body).status_code,409)
        self.due_auto(bid)
        with worker_connection() as db,patch("app.postgres_game_tactics.roll_attack_damage",return_value=2):
            self.assertEqual(tick_auto(db,fields),1)
        b=state()
        self.assertEqual((b["version"],b["turnId"],b["units"][0]["ap"]),(2,1,5))
        body.update(expectedVersion=2,action=dict(action,type="AUTO_PLAY",enabled=False))
        self.assertEqual(self.client.post(path,json=body).status_code,200)
        with worker_connection() as db:
            self.assertEqual(tick_auto(db,fields),0)
        self.assertFalse(state()["units"][0]["automaticPlay"])

    def test_worker_auto_disconnect(self):
        from app.postgres_game_auto import tick_auto
        from app.postgres_game_stream import disconnect
        grant,bid=self.enable_auto()
        disconnect(grant)
        self.due_auto(bid)
        with worker_connection() as db:
            self.assertEqual(tick_auto(db,self.client.app.state.fields),1)
        b=self.client.get("/v1/game/state").json()["battle"]
        self.assertFalse(b["units"][0]["automaticPlay"])
        self.assertEqual(b["units"][0]["ap"],9)

    def test_auto_session_replaced(self):
        from app.postgres_game_auto import tick_auto
        _,bid=self.enable_auto()
        self.login()
        self.due_auto(bid)
        with worker_connection() as db:
            self.assertEqual(tick_auto(db,self.client.app.state.fields),1)
        b=self.client.get("/v1/game/state").json()["battle"]
        self.assertFalse(b["units"][0]["automaticPlay"])
        self.assertEqual(b["units"][0]["ap"],9)

    def test_auto_next_turn_and_expiry(self):
        from app.postgres_game_auto import tick_auto
        from app.postgres_game_stream import delivery
        grant,bid=self.enable_auto()
        with worker_connection() as db, patch("app.postgres_game_tactics.roll_attack_damage",return_value=1), patch(
                "app.postgres_game_combat.roll_attack_damage",return_value=1):
            for _ in range(4):
                self.due_auto(bid)
                self.assertEqual(tick_auto(db,self.client.app.state.fields),1)
            state=self.client.get("/v1/game/state").json()["battle"]
            self.assertEqual((state["turnId"],state["units"][0]["ap"]),(2,5))
            self.assertEqual(self.client.get("/v1/game/state").json()["me"]["fp"], -2)
            with connect() as admin:
                admin.execute("UPDATE game.tickets SET expires=0 WHERE hash=%s",(grant["connection"],))
            delivery(grant,None,None)
            self.due_auto(bid)
            self.assertEqual(tick_auto(db,self.client.app.state.fields),1)
            unit=self.client.get("/v1/game/state").json()["battle"]["units"][0]
            self.assertEqual(unit["ap"],5)
            self.assertFalse(unit["automaticPlay"])

    def test_missing_auto_victory(self):
        self.check_auto_victory(legacy=True)

    def test_worker_auto_victory(self):
        self.check_auto_victory(legacy=False)

    def check_auto_victory(self, legacy):
        from app.postgres_game_auto import tick_auto
        with connect() as db:
            supporter=create_account(db,login_name=uuid4().hex,password=uuid4().hex)
        grant,bid=self.enable_auto(supporter)
        self.due_auto(bid)
        if legacy:
            with connect() as db:
                db.execute("UPDATE game.battles SET data=data-'format' WHERE id=%s", (bid,))
        def step(_):
            with worker_connection() as db:
                return tick_auto(db,self.client.app.state.fields)
        with patch("app.postgres_game_tactics.roll_attack_damage",return_value=10), patch(
                "app.application.party_rewards.randbelow",side_effect=[0,9]), ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(step,range(2))),1)
        state=self.client.get("/v1/game/state").json()
        self.assertIsNone(state["battle"])
        self.assertEqual(state["lastResult"]["result"],"WIN")
        self.assertNotIn("storySceneId", state["lastResult"])
        final = state["lastResult"]["finalAction"]
        self.assertTrue(final["executionId"].startswith(bid + ":"))
        self.assertTrue(final["presentationHits"][0]["targetHealthDepleted"])
        self.assertEqual(final["targetId"], final["presentationHits"][0]["targetId"])
        self.assertNotIn("targetHp", final)
        self.assertEqual(state["lastResult"], state["me"]["lastResult"])
        self.assertEqual(state["lastResult"]["materials"],[dict(materialId="timber",quantity=1,
                         name="마른 목질", nameTranslations=dict(ko="마른 목질", en="Dry Wood"))])
        with connect() as db:
            self.assertEqual(db.execute("SELECT count(*) AS n FROM game.account_rewards WHERE owner_id=%s",
                                        (supporter,)).fetchone()["n"],1)

    def test_player_auto_turn(self):
        _,bid=self.open_borrowed_combat(mage=True,auto=True)
        path="/v1/game/battle/commands"
        state=lambda: self.client.get("/v1/game/state").json()
        self.assertEqual(state()["me"]["fp"], -1)
        self.assertEqual(state()["me"]["automaticPattern"]["rules"][0]["actionId"],"fire_bolt")
        clear=dict(requestId=str(uuid4()),expectedVersion=3,pattern=None)
        self.assertEqual(self.client.post("/v1/game/battle/automatic-pattern",json=clear).status_code,409)
        action=dict(type="AUTO_TURN",battleId=bid,turnId=1)
        body=dict(requestId=str(uuid4()),expectedVersion=0,action=action)
        for extra in (dict(turnId=2),dict(targetId="enemy-0"),dict(endTurn=False)):
            self.assertEqual(self.client.post(path,json=dict(body,action=action|extra)).status_code,409)
        with patch("app.postgres_game_tactics.roll_attack_damage",return_value=2) as spell, patch(
                "app.postgres_game_combat.roll_attack_damage",return_value=1):
            result=self.client.post(path,json=body)
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(self.client.post(path,json=body).json(),result.json())
            self.assertEqual(spell.call_count,2)
        b=state()["battle"]
        self.assertEqual((b["version"],b["turnId"],b["units"][0]["ap"]),(1,2,9))
        body.update(requestId=str(uuid4()),expectedVersion=1,action=dict(action,type="SURRENDER",turnId=2))
        self.assertEqual(self.client.post(path,json=body).status_code,200)
        self.assertEqual(state()["me"]["fp"], -2)
        clear.update(expectedVersion=state()["me"]["version"])
        self.assertEqual(self.client.post("/v1/game/battle/automatic-pattern",json=clear).status_code,200)
        self.assertIsNone(state()["me"]["automaticPattern"])

    def test_skill_guard_retry_and_rejection(self):
        _, bid = self.open_borrowed_combat(mage=True)
        path = "/v1/game/battle/commands"
        state = lambda: self.client.get("/v1/game/state").json()["battle"]
        original = state()
        self.assertEqual(original["tactics"]["guardReduction"], 3050)
        for invalid in (dict(type="GUARD"), dict(type="SKILL", actionId="longsword_guard")):
            rejected = self.client.post(path, json=dict(requestId=str(uuid4()), expectedVersion=0,
                action=dict(invalid, battleId=bid, turnId=1)))
            self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertEqual(state(), original)
        body = dict(requestId=str(uuid4()), expectedVersion=0,
                    action=dict(type="SKILL", actionId="physical_guard", battleId=bid, turnId=1, endTurn=False))
        # 동료가 적을 한 번에 처치하면 다음 턴을 관찰할 수 없다.
        with patch("app.postgres_game_combat.roll_attack_damage", return_value=1):
            accepted = self.client.post(path, json=body)
            self.assertEqual(accepted.status_code, 200, accepted.text)
            self.assertEqual(self.client.post(path, json=body).json(), accepted.json())
        current = state()
        self.assertEqual((current["turnId"], current["version"]), (2, 1))
        self.assertEqual(current["log"][0]["apCost"], 1)

    def test_manual_spell_and_ap(self):
        _,bid=self.open_borrowed_combat(mage=True)
        path="/v1/game/battle/commands"
        state=lambda: self.client.get("/v1/game/state").json()
        self.assertEqual(state()["me"]["battleSkillLoadout"],["fire_magic"])
        self.assertEqual(set(state()["battle"]["battleSkillActions"]),{"fire_bolt","physical_guard"})
        change=dict(requestId=str(uuid4()),expectedVersion=2,skillIds=[])
        self.assertEqual(self.client.post("/v1/game/battle/loadout",json=change).status_code,409)
        action=dict(type="SKILL",actionId="fire_bolt",battleId=bid,turnId=1,targetId="enemy-0",endTurn=False)
        body=dict(requestId=str(uuid4()),expectedVersion=0,action=action)
        for bad in (dict(targetId=self.player),dict(actionId="ice_shard"),dict(targetId=None)):
            self.assertEqual(self.client.post(path,json=dict(body,action=action|bad)).status_code,409)
        with patch("app.postgres_game_tactics.roll_attack_damage",return_value=2):
            response=self.client.post(path,json=body)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json(),self.client.post(path,json=body).json())
        b=state()["battle"]
        self.assertEqual((b["version"],b["turnId"],b["units"][0]["ap"],b["units"][-1]["hp"]),(1,1,1,8))
        body.update(requestId=str(uuid4()),expectedVersion=1)
        malformed = self.client.post(path, json=dict(body, action=dict(action, type="ATTACK")))
        self.assertEqual(malformed.status_code, 409)
        self.assertIn("INVALID_ATTACK", malformed.text)
        self.assertEqual(state()["battle"], b)
        for attempt in (action, dict(action, type="ATTACK", actionId=None)):
            rejected=self.client.post(path,json=dict(body,action=attempt))
            self.assertEqual(rejected.status_code,409)
            self.assertIn("INSUFFICIENT_AP",rejected.text)
        self.assertEqual(state()["battle"],b)
        with patch("app.postgres_game_combat.roll_attack_damage",return_value=1):
            body["action"]=dict(type="END_TURN",battleId=bid,turnId=1)
            self.assertEqual(self.client.post(path,json=body).status_code,200)
        b=state()["battle"]
        self.assertEqual((b["turnId"],b["units"][0]["ap"]),(2,5))

    def test_borrowed_victory_distribution(self):
        with connect() as db:
            supporter=create_account(db,login_name=uuid4().hex,password=uuid4().hex)
            db.execute("""INSERT INTO game.players(id,data) VALUES
                (%s,jsonb_build_object('fp',71,'fpUpdatedAt',extract(epoch FROM clock_timestamp()),
                                      'fpLoginDate',NULL))""", (supporter,))
        loan,bid=self.open_borrowed_combat(supporter)
        path="/v1/game/battle/commands"
        body=dict(requestId=str(uuid4()),expectedVersion=0,action=dict(type="END_TURN",battleId=bid,turnId=1))
        with patch("app.postgres_game_combat.roll_attack_damage",return_value=10), patch(
                "app.application.party_rewards.randbelow",side_effect=[0,9]):
            win=self.client.post(path,json=body)
            self.assertEqual(win.json()["result"],"WIN")
            self.assertEqual(self.client.post(path,json=body).json(),win.json())
        state = self.client.get("/v1/game/state").json()
        self.assertEqual(state["me"]["fp"], -1)
        result = state["lastResult"]
        self.assertEqual(result["materials"],[dict(materialId="timber",quantity=1,
                         name="마른 목질", nameTranslations=dict(ko="마른 목질", en="Dry Wood"))])
        self.assertEqual(result["rewardDistribution"]["materials"][0]["mineQuantity"],1)
        self.assertNotIn(supporter,str(result))
        with connect() as db:
            lender = db.execute("SELECT data FROM game.players WHERE id=%s", (supporter,)).fetchone()
            self.assertEqual(lender["data"]["fp"], 71)
            stored=db.execute("SELECT materials FROM game.account_rewards WHERE owner_id=%s",(supporter,)).fetchall()
            self.assertEqual(stored,[dict(materials=[dict(materialId="timber",quantity=1)])])

    def test_borrowed_combat(self):
        from psycopg.types.json import Jsonb
        loan,bid=self.open_borrowed_combat()
        self.login()
        battle=self.client.get("/v1/game/state").json()["battle"]
        self.assertEqual(battle["units"][1]["name"],"helper")
        self.assertNotIn("equipment",str(battle))
        self.assertEqual(self.client.get("/v1/game/borrowed-party/participation").json()["excluded"][0]["reason"],"IN_BATTLE")
        with connect() as db:
            db.execute("UPDATE game.battles SET data=data||%s WHERE id=%s",
                (Jsonb(dict(equipmentWearPolicy=dict(chanceBasisPoints=10000,loss=1))),bid))
            db.execute("UPDATE game.player_loans SET expires_at=2 WHERE id=%s",(loan,))
        path="/v1/game/battle/commands"
        def action(kind,version,**kwargs):
            return dict(requestId=str(uuid4()),expectedVersion=version,
                        action=dict(type=kind,battleId=bid,turnId=version+1,**kwargs))
        self.assertEqual(self.client.post(path,json=action("ATTACK",0,targetId="loan:"+loan)).status_code,409)
        with patch("app.postgres_game_combat.roll_attack_damage",return_value=2):
            first=self.client.post(path,json=action("END_TURN",0))
            self.assertEqual(first.status_code,200,first.text)
        state=self.client.get("/v1/game/state").json()
        self.assertEqual([u["hp"] for u in state["battle"]["units"]],[4,7,8])
        self.assertEqual(state["me"]["fp"], -2)
        finish=action("SURRENDER",1)
        closed=self.client.post(path,json=finish)
        self.assertEqual(closed.json()["result"],"SURRENDER")
        self.assertEqual(self.client.post(path,json=finish).json(),closed.json())
        with connect() as db:
            saved=db.execute("SELECT * FROM game.player_loans WHERE id=%s",(loan,)).fetchone()
            self.assertEqual(saved["health_state"]["hp"],6)
            self.assertEqual(saved["health_state"]["hpFractionHundredths"],25)
            self.assertIsNone(saved["health_state"]["battleId"])
            self.assertEqual(saved["health_state"]["version"],2)
            self.assertEqual(saved["health_state"]["lastSettledBattleId"],bid)
            self.assertEqual(saved["equipment_state"]["slots"]["main_hand"]["currentDurability"],0)
            self.assertEqual(saved["snapshot"]["equipmentLoadout"]["slots"]["main_hand"]["currentDurability"],1)

    def equipped_weapon(self, db, source):
        from app.postgres_game_inventory import catalog, history
        from psycopg.types.json import Jsonb
        spec = dict(catalog()["craft"]["leather-vest"], slot="main_hand")
        row = db.execute("""INSERT INTO game.equipment_instances(id,owner_player_id,definition_id,
            definition_version,definition_snapshot,current_durability,max_durability,created_at,
            equipped_slot,origin_contract_id)
            VALUES (%s,%s,'weapon',%s,%s,55,60,1,'main_hand',%s) RETURNING *""",
            (str(uuid4()), self.player, spec["version"], Jsonb(spec), str(uuid4()))).fetchone()
        history(db, row, "EQUIPPED", source, 1)
        return row

    def test_missing_weapon_retry(self):
        from app.postgres_game_inventory import catalog, entry
        from psycopg.types.json import Jsonb

        bid = self.solo_combat(prepare_only=True)
        with connect() as db:
            row = self.equipped_weapon(db, bid)
            iid = row["id"]
            equipped = dict(version=1, slots=dict(main_hand=entry(row)))
            db.execute("""UPDATE game.battles SET data=jsonb_set(data,'{units,0,equipment}',%s)
                WHERE id=%s""", (Jsonb(equipped), bid))
            equipped["slots"]["main_hand"].pop("stateVersion")
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                       (Jsonb(dict(equipmentLoadout=equipped)), self.player))
        cmd = dict(requestId=str(uuid4()), expectedVersion=0,
                   action=dict(type="ATTACK", battleId=bid, turnId=1, targetId="enemy-0"))
        with patch("app.postgres_game_inventory.secrets.randbelow", return_value=0):
            path = "/v1/game/battle/commands"
            response = self.client.post(path, json=cmd)
            self.assertEqual(response.status_code, 200, response.text[:200])
            self.assertEqual(self.client.post(path, json=cmd).json(), response.json())
        self.login()
        item = self.client.get("/v1/game/equipment").json()["slots"]["main_hand"]
        self.assertEqual((item["instanceId"], item["stateVersion"], item["currentDurability"]),
                         (iid, 2, 55-catalog()["wear"]["loss"]))
        with connect() as db:
            n = db.execute("""SELECT count(*) AS n FROM game.equipment_history
                WHERE instance_id=%s AND event_kind='WORN' AND source_id=%s""", (iid, bid)).fetchone()
            self.assertEqual(n["n"], 1)

    def test_worker_charges_story_owner_once_and_rolls_back_with_turn(self):
        from app.application import account_field_points
        from app.application.battle_turn import charge_leader_turn
        from psycopg.types.json import Jsonb

        child = self.legacy_player()
        points = dict(fp=0, fpFractionHundredths=75, fpPrecisionPolicyVersion=2,
                      fpUpdatedAt=100, fpLoginDate="2026-12-01")
        with connect() as db:
            db.execute("UPDATE game.players SET data=data || %s WHERE id=%s", (Jsonb(points), self.player))

        def locked_player(db):
            return db.execute("SELECT id,data FROM game.players WHERE id=%s FOR UPDATE", (child,)).fetchone()

        def charge(db):
            player = locked_player(db)
            battle = dict(status="ACTIVE", turnId=3, participants=[child], units=[dict(id=child)])
            charge_leader_turn(db, player, battle, 280)
            charge_leader_turn(db, player, battle, 280)
            self.assertNotIn("fp", player["data"])
            projected = account_field_points.for_view(db, player)
            self.assertEqual((projected["fp"], projected["fpFractionHundredths"]), (0, 75))
            self.assertEqual(projected["fpLoginDate"], "2026-12-01")
            self.assertEqual((battle["fpPayerId"], battle["fpChargedTurnId"]), (child, 3))

        with worker_connection() as worker:
            with connect() as pending, worker.transaction():
                pending.execute("SELECT id FROM game.players WHERE id=%s FOR UPDATE", (self.player,))
                self.assertFalse(account_field_points.lock_battle_account(worker, locked_player(worker)))
            with self.assertRaisesRegex(RuntimeError, "rollback"), worker.transaction():
                charge(worker)
                raise RuntimeError("rollback")
            with worker.transaction():
                self.assertEqual(account_field_points.for_view(worker, locked_player(worker)), points)
                charge(worker)
            with worker.transaction():
                saved = account_field_points.for_view(worker, locked_player(worker))
                self.assertEqual((saved["fp"], saved["fpUpdatedAt"]), (0, 280))

    def test_legacy_battle_charges_only_next_turn(self):
        _, bid = self.open_borrowed_combat(terrain=True)
        with connect() as db:
            db.execute("""UPDATE game.battles SET data=data-'fpPayerId'-'fpChargedTurnId' WHERE id=%s""", (bid,))
            db.execute("""UPDATE game.players SET data=data || '{"fp":7}'::jsonb WHERE id=%s""", (self.player,))
        path = "/v1/game/battle/commands"
        action = dict(type="MOVE", endTurn=False, battleId=bid, turnId=1, position=dict(column=2, row=0))
        first = self.client.post(path, json=dict(requestId=str(uuid4()), expectedVersion=0, action=action))
        self.assertEqual(first.json()["state"]["me"]["fp"], 7)
        second = dict(requestId=str(uuid4()), expectedVersion=1,
                      action=dict(type="END_TURN", battleId=bid, turnId=1))
        with patch("app.postgres_game_combat.roll_attack_damage", return_value=1):
            result = self.client.post(path, json=second)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["state"]["battle"]["turnId"], 2)
        self.assertEqual(result.json()["state"]["me"]["fp"], 6)
        self.assertEqual(self.client.post(path, json=second).json(), result.json())

    def test_battle_points_reconnect_and_final_action(self):
        bid = self.solo_combat(prepare_only=True)
        self.login()
        route = "/v1/game/battle/commands"
        state = self.client.get("/v1/game/state").json()
        self.assertEqual(state["me"]["fp"], -1)
        self.assertNotIn("fpPayerId", state["battle"])
        body = dict(requestId=str(uuid4()), expectedVersion=0,
                    action=dict(type="SURRENDER", battleId=bid, turnId=1))
        result = self.client.post(route, json=body)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json(), self.client.post(route, json=body).json())
        self.assertEqual(self.client.get("/v1/game/state").json()["me"]["fp"], -1)

    def test_solo_combat(self):
        self.solo_combat(prepare_only=False)

    def test_spore_snail_reconnect_and_reward_retry(self):
        from app.domain.spore_snail import SPECIES
        from app.postgres_game_achievements import has_completed_species_hunt

        battle_id = self.solo_combat(prepare_only=True, species=SPECIES)
        route = "/v1/game/battle/commands"
        for version in range(4):
            self.login()
            battle = self.client.get("/v1/game/state").json()["battle"]
            hero, snail = battle["units"]
            self.assertEqual(snail["monsterTypeId"], SPECIES)
            self.assertEqual(snail.get("sporePhase"), (None, "warning", "spent", "spent")[version])
            self.assertEqual(hero.get("sporePoisonActions"), (None, None, 2, 1)[version])
            command = dict(requestId=str(uuid4()), expectedVersion=version, action=dict(
                type="ATTACK", battleId=battle_id, turnId=battle["turnId"], targetId=snail["id"]))
            with patch("app.postgres_game_combat.roll_attack_damage", side_effect=lambda _, maximum: min(7, maximum)):
                result = self.client.post(route, json=command)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json(), self.client.post(route, json=command).json())
        self.assertEqual(result.json()["result"], "WIN")
        self.login()
        self.assertIsNone(self.client.get("/v1/game/state").json()["battle"])
        with connect() as db:
            saved = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            self.assertTrue(has_completed_species_hunt(saved, SPECIES))
            self.assertEqual(saved["materials"]["snail-shell"], 1)
            for table in ("hunt_ledger", "rewards"):
                count = db.execute(f"SELECT count(*) AS n FROM game.{table} WHERE player=%s", (self.player,))
                self.assertEqual(count.fetchone()["n"], 1)

    def solo_combat(self, prepare_only, species=None):
        from app.postgres_game_world import initialize
        from app.postgres_game_field import tick_field
        from psycopg.types.json import Jsonb

        name = "solo-" + uuid4().hex
        pos = dict(column=3, row=2)
        target = dict(column=4, row=2)
        monster = dict(id="beast", state="AVAILABLE", position=target, disposition="PASSIVE",
                       monsterInstanceId=str(uuid4()), movement=dict(mode="STATIONARY"))
        world = dict(version=0, status="OPEN", mapDefinitionId=name, monsters=[monster])
        group = dict(placement=dict(type="FIXED", positions=[target]), disposition="PASSIVE",
                     movement=dict(mode="STATIONARY", interval=5, radius=1), respawnSeconds=30)
        field = dict(name=name, spawn=dict(startPoint=dict(column=0, row=0), safeRadius=1),
                     sizes={"beast":"small"}, cells={(0,1),(4,2)}, arenas=["sample"],
                     slots={"beast":dict(encounter=dict(speciesId="sample", sizeClass="small", enemyCount=1), group=group, index=0)},
                     species={"sample":dict(body=1, supportLevel=0, attackPercent=100, hp=1, defense=1, range=[1,1])},
                     drops={"sample":dict(coins=3, materials=[dict(materialId="timber", chanceBasisPoints=10000,
                                                                 minimum=6, maximum=6)])})
        board = dict(columns=2, rows=1, blocked=[], elevations=[[0,0]],
                     allySpawns=[dict(column=0,row=0)], enemySpawns=[dict(column=1,row=0)])
        if species:
            from app.hunt_drops import release
            from app.monster_profiles import profiles
            _, encounters, _, drops, _ = release()
            field["slots"]["beast"]["encounter"] = encounters[species]
            field["species"] = {species: profiles()[2][species]}
            field["drops"] = {species: drops[species]}
            field["sizes"]["beast"] = encounters[species]["sizeClass"]
        self.client.app.state.fields[name] = field
        with connect() as db:
            initialize(db, {name:world})
            data = dict(mode="FIELD", name="visitor", achievementSeasonId="first", version=0, coins=10,
                        hp=10, attributes=dict(body=1, intellect=1, spirit=1), position=pos)
            if species:
                data.update(hp=30, attributes=dict(body=5, intellect=1, spirit=1), skills=dict(physical_activity=2, monster_dissection=6))
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)", (self.player,name,Jsonb(data)))
        url = "/v1/game/encounters/reserve"
        reserve = dict(requestId=str(uuid4()), expectedVersion=0, monsterId="beast")
        with patch("app.postgres_game_combat.arena",return_value=board):
            opened = self.client.post(url, json=reserve)
            self.assertEqual(opened.status_code,200,opened.text)
            self.assertEqual(self.client.post(url, json=reserve).json(), opened.json())
        if prepare_only:
            return opened.json()["battleId"]
        self.login()
        state = self.client.get("/v1/game/state").json()
        battle = state["battle"]
        self.assertEqual(battle["id"], opened.json()["battleId"])
        sent = self.client.post("/v1/game/messages", json=dict(requestId=str(uuid4()),
                                expectedVersion=state["me"]["version"], text="전투 전용"))
        self.assert_equivalent_response(dict(state=sent.json()["state"]), dict(state=state))
        self.assertNotIn("전투 전용", str(state))
        with self.client.websocket_connect("/v1/chat/realtime") as ws:
            ws.send_json(self.chat_hello())
            frame = ws.receive_json()
            self.assertEqual(frame["room"], "battle:" + battle["id"])
            self.assertEqual(frame["room"], state["location"]["chatRoomId"])
            self.assertEqual(frame["messages"][0]["text"], "전투 전용")
        old_room = self.chat_hello()
        credentials = dict(login_name=uuid4().hex, password=uuid4().hex)
        with connect() as db:
            viewer_id = create_account(db, **credentials)
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)",
                       (viewer_id, name, Jsonb(dict(data, name="watcher"))))
        viewer = TestClient(self.client.app)
        self.addCleanup(viewer.close)
        login = viewer.post("/v1/auth/community/login", json=credentials)
        viewer.headers["Authorization"] = "Bearer " + login.json()["access_token"]
        root = "/v1/game/spectating/"
        messages = root + battle["id"] + "/messages"
        listing = viewer.get("/v1/game/state").json()
        self.assertEqual(listing["monsters"][0]["spectatableBattleId"], battle["id"])
        self.assertEqual(viewer.get(messages).status_code, 403)
        watch = dict(requestId=str(uuid4()), battleId=battle["id"], monsterId="beast", expectedVersion=0)
        self.assertEqual(viewer.post(root+"join", json=dict(watch, monsterId="wrong")).status_code, 409)
        joined = viewer.post(root+"join", json=watch)
        self.assertEqual(joined.status_code, 200, joined.text)
        self.assert_equivalent_response(viewer.post(root+"join", json=watch).json(), joined.json())
        view = joined.json()["state"]["spectating"]
        self.assertEqual(view["id"], battle["id"])
        self.assertFalse({"hp","id","attack","defense"} & set(view["units"][0]))
        self.assertNotIn(self.player, str(view))
        self.assertEqual(viewer.get(messages).json(), {"entries":[]})
        chat = dict(requestId=str(uuid4()), battleId=battle["id"], expectedVersion=1, text="응원합니다")
        from app.postgres_game_stream import delivery
        grant = dict(player=self.player, generation=state["generation"])
        _, mark, revision = delivery(grant, None, None)
        posted = viewer.post(root+"messages", json=chat)
        frames, current_mark, revision = delivery(grant, mark, revision)
        self.assertEqual(current_mark, mark)
        self.assertEqual(frames[0]["state"]["spectatorChatRevision"], posted.json()["messageId"])
        self.assertNotIn(chat["text"], str(frames))
        self.assertEqual(delivery(grant, current_mark, revision)[0], [])
        self.assertEqual(posted.status_code, 200, posted.text)
        self.assert_equivalent_response(viewer.post(root+"messages", json=chat).json(), posted.json())
        self.assertEqual(self.client.get(messages).json(), viewer.get(messages).json())
        self.assertEqual([e["text"] for e in viewer.get(messages).json()["entries"]], ["응원합니다"])
        self.assertNotIn("응원합니다", str(viewer.get("/v1/game/state").json()))
        leave = dict(requestId=str(uuid4()), battleId=battle["id"], expectedVersion=1)
        self.assertEqual(viewer.post(root+"leave", json=leave).status_code, 200)
        self.assertEqual(viewer.get(messages).status_code, 403)
        self.assertEqual(viewer.post(root+"messages", json=chat).status_code, 403)
        watch.update(requestId=str(uuid4()), expectedVersion=2)
        self.assertEqual(viewer.post(root+"join", json=watch).status_code, 200)
        self.assertNotIn("healthBand", view["units"][1])
        self.assertNotIn("damageRandom", str(state))
        self.assertNotIn("drops", str(state))
        path = "/v1/game/battle/commands"
        action = dict(type="ATTACK", battleId=battle["id"], targetId="enemy-0", turnId=1)
        body = dict(requestId=str(uuid4()), expectedVersion=0, action=action)
        self.assertEqual(self.client.post(path,json=dict(body,expectedVersion=2)).status_code,409)
        self.assertEqual(self.client.post(path,json=dict(body,action=dict(action,turnId=2))).status_code,409)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.client.post(path,json=body).json(),range(2)))
        self.assertEqual(results[0],results[1])
        self.assertEqual(results[0]["result"], "WIN")
        with connect() as db:
            row = db.execute("SELECT data FROM game.battles WHERE id=%s", (battle["id"],)).fetchone()
            self.assertNotIn("spectatorMessages", row["data"])
        finished = viewer.get("/v1/game/state").json()
        self.assertIsNone(finished["spectating"])
        outcome = finished["me"]["spectatorResult"]
        self.assertEqual((outcome["id"], outcome["result"]), (battle["id"], "WIN"))
        self.assertEqual(outcome["finalActions"][-1]["presentation"]["targetIndex"], 1)
        self.assertEqual(viewer.get(messages).status_code, 409)
        leave.update(requestId=str(uuid4()), expectedVersion=3)
        self.assertEqual(viewer.post(root+"leave", json=leave).status_code, 200)
        with connect() as db:
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                       (Jsonb(dict(spectatorResult=outcome)),viewer_id))
        restored = viewer.get("/v1/game/state").json()
        self.assertEqual(restored["me"]["spectatorResult"], outcome)
        leave.update(requestId=str(uuid4()), expectedVersion=restored["me"]["version"])
        closed = viewer.post(root+"leave", json=leave)
        self.assertNotIn("spectatorResult", closed.json()["state"]["me"])
        state = self.client.get("/v1/game/state").json()
        from starlette.websockets import WebSocketDisconnect
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/v1/chat/realtime") as ws:
                ws.send_json(old_room)
                ws.receive_json()
        with self.client.websocket_connect("/v1/chat/realtime") as ws:
            ws.send_json(self.chat_hello())
            frame = ws.receive_json()
            self.assertEqual(frame["room"], state["location"]["chatRoomId"])
            self.assertEqual(frame["messages"], [])
        self.assertEqual(state["me"]["coins"],13)
        self.assertIsNone(state["battle"])
        self.assertEqual(state["monsters"],[])
        with connect() as db:
            for table in ("hunt_ledger","rewards"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM game.{table} WHERE player=%s",
                                            (self.player,)).fetchone()["count"],1)
            self.assertEqual(db.execute("SELECT data FROM game.players WHERE id=%s",(self.player,)).fetchone()
                             ["data"]["materials"],{"timber":6})
        with worker_connection() as worker:
            self.assertFalse(tick_field(worker,name,field))
        with connect() as db:
            db.execute("UPDATE game.channels SET data=jsonb_set(data,'{monsters,0,until}','0') WHERE id=%s",(name,))
        with worker_connection() as worker:
            self.assertTrue(tick_field(worker,name,field))
        with connect() as db:
            after = db.execute("SELECT data FROM game.channels WHERE id=%s",(name,)).fetchone()["data"]["monsters"][0]
            self.assertEqual(after["state"],"AVAILABLE")
            self.assertNotEqual(after["monsterInstanceId"],monster["monsterInstanceId"])
        # 첫 승리 뒤 빚이 남으면 신규 조우를 거절한다. 180초 후 0 FP에서 다시 시작할 수 있다.
        self.assertEqual(state["me"]["fp"], -1)
        blocked = self.client.post(url, json=dict(reserve, requestId=str(uuid4()), expectedVersion=2))
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json()["code"], "INSUFFICIENT_FP")
        for route, args in (
            ("/v1/game/rest/start", {}),
            ("/v1/game/consumables/use", dict(itemId="potion")),
            ("/v1/game/skills/first-aid", {}),
            ("/v1/game/moves", dict(position=pos)),
        ):
            rejected = self.client.post(route, json=dict(requestId=str(uuid4()), expectedVersion=2, **args))
            self.assertEqual(rejected.json().get("code"), "INSUFFICIENT_FP", (route, rejected.text))
        with connect() as db:
            db.execute("""UPDATE game.players SET data=data || jsonb_build_object(
                       'hp',1,'fpUpdatedAt',extract(epoch FROM clock_timestamp())-180) WHERE id=%s""",
                       (self.player,))
        with patch("app.postgres_game_combat.arena", return_value=board):
            new = self.client.post(url, json=dict(reserve, requestId=str(uuid4()),expectedVersion=2)).json()
        loss = self.client.post(path,json=dict(requestId=str(uuid4()),expectedVersion=0,
            action=dict(type="END_TURN", battleId=new["battleId"], turnId=1))).json()
        self.assertEqual(loss["result"], "LOSE")
        lost = self.client.get("/v1/game/state").json()["me"]
        self.assertEqual(lost["fp"], -1)
        self.assertEqual(lost["position"],dict(column=0,row=1))
        self.assertTrue(lost["healthRecoveryPending"])
        with connect() as db:
            db.execute("""UPDATE game.players SET data=jsonb_set(data,'{soloRecoveryAt}',
                       to_jsonb(extract(epoch FROM clock_timestamp())-301)) WHERE id=%s""",(self.player,))
        with worker_connection() as worker:
            self.assertTrue(tick_field(worker,name,field))
        recovered = self.client.get("/v1/game/state").json()["me"]
        self.assertEqual(recovered["hp"],5)
        self.assertFalse(recovered["healthRecoveryPending"])


        # 전투 전리품만으로 기본 무기를 제작한다.
        self.shop = "/v1/game/workshops/community/"
        self.gear = "/v1/game/equipment"
        self.make_item(dict(collectionId="timber",grade="low",quantity=3),"refining_contracts")
        crafted = self.make_item(dict(kind="craft",targetId="training-longsword"),"equipment_craft_contracts")
        loadout = dict(requestId=str(uuid4()),slot="main_hand",expectedVersion=crafted["version"],
                       instanceId=crafted["instanceId"],expectedInstanceVersion=1)
        self.assertEqual(self.client.post(self.gear+"/loadout",json=loadout).status_code,200)
        self.assertEqual(self.client.get(self.gear).json()["slots"]["main_hand"]["definitionId"],"training-longsword")
        from app.postgres_game_inventory import wear_weapon
        with api_connection() as db, patch("app.postgres_game_inventory.secrets.randbelow",return_value=0):
            player = db.execute("SELECT id,data FROM game.players WHERE id=%s FOR UPDATE",(self.player,)).fetchone()
            wear_weapon(db,player,dict(id="sample",equipmentWearPolicy=dict(loss=1,chanceBasisPoints=1000)),1)
            self.assertEqual(player["data"]["equipmentLoadout"]["slots"]["main_hand"]["currentDurability"],29)
            db.rollback()

    def test_guild_growth(self):
        from app.postgres_game_guild import eligible, total_cp, growth_status, rested
        data = dict(cpLedger=[dict(scope="GENERAL", amount=90),dict(scope="SEASONAL", amount=20),
                              dict(scope="INITIAL",amount=200)],
                    seasonTransitions=[dict(adjustment=80),dict(resetPolicy="new_life"),dict(adjustment=-10)])
        self.assertEqual(total_cp(data),100)
        for value in (80,120):
            self.assertTrue(eligible(100,value))
        for value in (79,121):
            self.assertFalse(eligible(100,value))
        self.assertEqual(growth_status(100,dict(snapshot={})), "MIGRATION_REQUIRED")
        self.assertEqual(growth_status(100,dict(snapshot=dict(partyGrowthSnapshot=dict(version=1,totalCP=121)))), "OUT_OF_RANGE")
        pos = dict(column=1,row=1)
        player = dict(seen=120,data=dict(position=pos,lastMapId="field"))
        health = dict(fieldRestSettledAt=0,hp=1,attributes=dict(body=1),healthRecoveryPending=True)
        projected = rested(health,player,1000,{"field":dict(spawn=dict(startPoint=pos,safeRadius=0))})
        self.assertEqual(projected["hp"],5)
        self.assertFalse(projected["healthRecoveryPending"])
        self.assertEqual(health["hp"],1)

    def test_guild_formation(self):
        from psycopg.types.json import Jsonb
        city = "iseulon"
        guild = city + "-guild"
        entrance = dict(column=12,row=13)
        self.client.app.state.fields[city] = dict(facilities=[dict(facilityId=guild,entrance=entrance)])
        root = "/v1/game/guilds/"+guild+"/"
        candidates = root+"party-candidates"
        add = root.replace("v1","v2")+"party-members"
        status = "/v1/game/borrowed-party/participation"
        loans = "/v2/players/me/loans"
        creds = dict(login_name=uuid4().hex,password=uuid4().hex)
        def citizen(pid):
            return dict(playerId=pid,cityId=city,source="initial",startsAt=0,expiresAt=4102444800)
        def body(pid,version):
            return dict(playerId=pid,requestId=str(uuid4()),expectedVersion=version)
        with connect() as db:
            channel = "guild-" + uuid4().hex
            db.execute("INSERT INTO game.channels(id,data) VALUES (%s,%s)",
                       (channel,Jsonb(dict(mapDefinitionId=city,version=0,status="OPEN",monsters=[]))))
            db.execute("INSERT INTO game.channel_directory(channel_id,map_definition_id,address) VALUES (%s,%s,'guild1')",
                       (channel,city))
            source = create_account(db,**creds)
            for pid in (self.player,source):
                data = dict(mode="FIELD",name="visitor",achievementSeasonId="first",version=0,
                            hp=9,position=entrance,attributes=dict(body=1,intellect=1,spirit=1),
                            cpLedger=[dict(scope="GENERAL",amount=1)],skills=dict(literacy=1),
                            citizenships=[citizen(pid)] if pid==source else [])
                db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)",(pid,channel,Jsonb(data)))
        peer = TestClient(self.client.app)
        self.addCleanup(peer.close)
        login = peer.post("/v1/auth/community/login",json=creds).json()
        peer.headers["Authorization"] = "Bearer "+login["access_token"]
        self.assertEqual(self.client.get(candidates).status_code,409)
        self.assertEqual(self.client.post(add,json=body(source,0)).status_code,409)
        with connect() as db:
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                       (Jsonb(dict(citizenships=[citizen(self.player)],position=dict(column=0,row=0))),self.player))
        self.assertEqual(self.client.get(candidates).status_code,409)
        with connect() as db:
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",(Jsonb(dict(position=entrance)),self.player))
        self.assertEqual(self.client.post(add,json=body(source,0)).status_code,409)
        reg = dict(registered=True,expectedVersion=0)
        self.assertEqual(peer.post(root+"registration",json=reg).json()["playerVersion"],1)
        self.assertEqual(peer.post(root+"registration",json=reg).json()["playerVersion"],1)
        self.assertEqual(peer.get("/v1/game/guild-recruitments").json()["entries"][0]["cityId"],city)
        page = self.client.get(candidates.replace("v1","v2")).json()
        self.assertEqual(page["guildEntries"][0]["playerId"],"guild:novice")
        self.assertEqual(page["entries"],[dict(playerId=source,source="USER",name="visitor",
            status="AVAILABLE",cpEligible=True,remainingBorrowerSlots=3)])
        self.assertEqual(self.client.get(candidates,params={"after":source}).json()["guildEntries"],[])
        with connect() as db:
            for _ in range(3):
                db.execute("""INSERT INTO game.player_loans(id,source_player_id,owner_account_id,borrower_account_id,
                    request_id,snapshot,started_at,expires_at) VALUES (%s,%s,%s,%s,%s,'{}',1,4102444800)""",
                    (str(uuid4()),source,source,uuid4().hex,str(uuid4())))
        self.assertEqual(self.client.get(candidates).json()["entries"][0]["status"],"CAPACITY_FULL")
        self.assertEqual(self.client.post(add,json=body(source,0)).status_code,409)
        with connect() as db:
            db.execute("UPDATE game.player_loans SET expires_at=2 WHERE source_player_id=%s",(source,))
        command = body(source,0)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _:self.client.post(add,json=command).json(),range(2)))
        self.assert_equivalent_response(results[0],results[1])
        receipt = results[0]["receipt"]
        lid = receipt["loanId"]
        self.assertEqual(self.client.get("/v1/game/borrowed-party-results/"+command["requestId"]).json(),receipt)
        self.assertEqual(self.client.post(add,json=dict(command,playerId="guild:novice")).status_code,409)
        self.assertEqual(self.client.post(add,json=body(source,1)).status_code,409)
        self.assertEqual(self.client.get(candidates).json()["entries"][0]["status"],"ALREADY_BORROWED")
        listed = self.client.get(loans).json()["entries"][0]
        self.assertEqual(listed["expiresAt"]-listed["startedAt"],7*86400)
        self.assertNotIn("owner_account_id",listed)
        self.assertEqual(peer.get(loans).json()["entries"],[])
        remove = "/v1/game/borrowed-party/"+lid+"/remove"
        self.assertEqual(self.client.post(remove,json=dict(requestId=str(uuid4()),expectedVersion=1)).status_code,200)
        with connect() as db:
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                       (Jsonb(dict(cpLedger=[dict(scope="GENERAL",amount=100)])),source))
        self.assertEqual(self.client.post(add,json=body(source,2)).json()["receipt"]["loanId"],lid)
        self.assertEqual(self.client.post(root+"party-members",json=body("guild:novice",3)).status_code,200)
        self.assertEqual({m["sourceKind"] for m in self.client.get(status).json()["participants"]},{"USER","GUILD"})
        self.assertEqual(len(self.client.get("/v1/game/loans").json()["entries"]),2)
        with connect() as db:
            db.execute("UPDATE game.player_loans SET health_state=health_state||%s WHERE id=%s",(Jsonb(dict(hp=0)),lid))
        self.assertEqual(self.client.get(status).json()["excluded"][0]["reason"],"RECOVERY_PENDING")
        with connect() as db:
            db.execute("UPDATE game.player_loans SET health_state=health_state||%s WHERE id=%s",(Jsonb(dict(battleId="busy")),lid))
        self.assertEqual(self.client.get(status).json()["excluded"][0]["reason"],"IN_BATTLE")
        with connect() as db:
            db.execute("UPDATE game.player_loans SET started_at=0,expires_at=1 WHERE id=%s",(lid,))
        self.assertEqual(self.client.get(status).json()["excluded"][0]["reason"],"EXPIRED")
        self.assertEqual(peer.post(root+"registration",json=dict(registered=False,expectedVersion=1)).status_code,200)
        self.assertEqual(self.client.get(candidates).json()["entries"],[])

    def coop_pair(self):
        from psycopg.types.json import Jsonb
        from app.postgres_game_stream import consume, delivery
        self.workshop_player()
        creds = dict(login_name=uuid4().hex,password=uuid4().hex)
        key = str(uuid4())
        cells = [dict(column=i,row=0) for i in range(4)]
        with connect() as db:
            other = create_account(db,**creds)
            row = db.execute("SELECT channel,data FROM game.players WHERE id=%s",(self.player,)).fetchone()
            channel = row["channel"]
            data = dict(row["data"],partyId=key,position=cells[1],hp=10,
                        attributes=dict(body=1,intellect=1,spirit=1),skills=dict(physical_activity=1))
            db.execute("UPDATE game.players SET data=%s WHERE id=%s",(Jsonb(data),self.player))
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)",
                       (other,channel,Jsonb(dict(data,name="peer",position=cells[3]))))
            party = dict(id=key,leader=self.player,members=[self.player,other])
            monster = dict(id="m",position=cells[2],monsterInstanceId=str(uuid4()),state="AVAILABLE")
            db.execute("UPDATE game.channels SET data=data||%s WHERE id=%s",
                       (Jsonb(dict(parties={key:party},reservations={},monsters=[monster])),channel))
        field=dict(name=channel,spawn=dict(startPoint=cells[0],safeRadius=0),cells={(i,0) for i in range(4)},
            arenas=["sample"],slots={"m":dict(encounter=dict(speciesId="blob",enemyCount=1),group=dict(respawnSeconds=30))},
            species={"blob":dict(body=1,supportLevel=0,attackPercent=100,hp=5,defense=1,range=[1,1])},
            drops={"blob":dict(coins=3,materials=[dict(materialId="timber",chanceBasisPoints=10000,minimum=3,maximum=3)])})
        self.client.app.state.fields[channel]=field
        board=dict(columns=4,rows=1,blocked=[],elevations=[[0]*4],allySpawns=cells[:2],enemySpawns=[cells[2]])
        for mock in (patch("app.postgres_game_combat.arena",return_value=board),
                     patch("app.postgres_game_coop.select_battle_positions",return_value=dict(ally=cells[:2]))):
            mock.start()
            self.addCleanup(mock.stop)
        peer=TestClient(self.client.app)
        self.addCleanup(peer.close)
        login=peer.post("/v1/auth/community/login",json=creds).json()
        peer.headers["Authorization"]="Bearer "+login["access_token"]
        for client in (self.client,peer):
            delivery(consume(client.post("/v1/realtime/tickets").json()["ticket"]),None,None)
        return peer,channel

    def coop_request(self,client,path,**kwargs):
        current = client.get("/v1/game/state")
        self.assertEqual(current.status_code, 200, current.text[:300])
        state = current.json()
        version=state["battle"]["version"] if "action" in kwargs else state["me"]["version"]
        body=dict(requestId=str(uuid4()),expectedVersion=version,**kwargs)
        url="/v1/game/"+path
        response=client.post(url,json=body)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(client.post(url,json=body).json(),response.json())
        return response.json()

    def test_coop_chat_before_ready(self):
        """웹은 전투방에 연결한 뒤 READY를 보낸다. 발송은 전원 준비가 끝나야 한다."""
        peer, _ = self.coop_pair()
        reservation = self.coop_request(self.client, "encounters/reserve", monsterId="m")
        battle_id = self.coop_request(peer, "encounters/ready", reservationId=reservation["reservationId"])["battleId"]
        for client in (self.client, peer):
            pending = client.get("/v1/game/state").json()
            self.assertEqual(pending["battle"]["status"], "PREPARING")
            ticket = client.post("/v1/chat/tickets")
            self.assertEqual(ticket.status_code, 200, ticket.json().get("code"))
            with client.websocket_connect("/v1/chat/realtime") as socket:
                socket.send_json(dict(ticket=ticket.json()["ticket"], protocolVersion=2))
                self.assertEqual(socket.receive_json()["room"], "battle:" + battle_id)
            denied = client.post("/v1/game/messages", json=dict(
                requestId=str(uuid4()), expectedVersion=pending["me"]["version"], text="준비 중"))
            self.assertEqual(denied.status_code, 409)
            self.assertEqual(denied.json()["code"], "INVALID_STATE")
            self.coop_request(client, "battle/commands", action=dict(
                type="READY", battleId=battle_id, turnId=pending["battle"]["turnId"]))

        active = self.client.get("/v1/game/state").json()
        self.assertEqual(active["battle"]["status"], "ACTIVE")
        sent = self.client.post("/v1/game/messages", json=dict(
            requestId=str(uuid4()), expectedVersion=active["me"]["version"], text="전투 시작"))
        self.assertEqual(sent.status_code, 200, sent.json().get("code"))

    def test_coop_turns_and_rewards(self):
        peer,_=self.coop_pair()
        reserve="encounters/reserve"
        self.assertEqual(peer.post("/v1/game/"+reserve,json=dict(requestId=str(uuid4()),
                         expectedVersion=0,monsterId="m")).status_code,409)
        rid=self.coop_request(self.client,reserve,monsterId="m")["reservationId"]
        self.assertEqual(peer.get("/v1/game/state").json()["reservation"]["id"],rid)
        bid=self.coop_request(peer,"encounters/ready",reservationId=rid)["battleId"]
        action=lambda kind:dict(type=kind,battleId=bid,turnId=1)
        path="battle/commands"
        self.coop_request(self.client,path,action=action("READY"))
        self.coop_request(peer,path,action=action("READY"))
        state=peer.get("/v1/game/state").json()["battle"]
        self.assertEqual(state["currentActorId"],self.player)
        body=dict(requestId=str(uuid4()),expectedVersion=2,action=action("END_TURN"))
        self.assertEqual(peer.post("/v1/game/"+path,json=body).status_code,409)
        self.coop_request(self.client,path,action=action("END_TURN"))
        with patch("app.postgres_game_combat.roll_attack_damage",return_value=5):
            win=self.coop_request(peer,path,action=dict(action("ATTACK"),targetId="enemy-0",turnId=2))
        self.assertEqual(win["result"],"WIN")
        results=[c.get("/v1/game/state").json()["lastResult"] for c in (self.client,peer)]
        self.assertEqual(sorted(r["coins"] for r in results),[1,2])
        self.assertEqual(sorted(r["materials"][0]["quantity"] for r in results),[1,2])

    def test_coop_round_and_unanimous_surrender(self):
        peer,_=self.coop_pair()
        rid=self.coop_request(self.client,"encounters/reserve",monsterId="m")["reservationId"]
        bid=self.coop_request(peer,"encounters/ready",reservationId=rid)["battleId"]
        def issue(client,kind,turn):
            return self.coop_request(client,"battle/commands",action=dict(type=kind,turnId=turn,battleId=bid))
        def balance(client):
            return client.get("/v1/game/state").json()["me"].get("fp", 0)

        issue(self.client, "READY", 1)
        self.assertEqual((balance(self.client), balance(peer)), (0, 0))
        issue(peer, "READY", 1)
        self.assertEqual((balance(self.client), balance(peer)), (-1, 0))
        self.coop_request(self.client,"battle/commands",action=dict(
            type="SKILL",actionId="physical_guard",turnId=1,battleId=bid))
        with patch("app.postgres_game_combat.roll_attack_damage",return_value=2):
            issue(peer,"END_TURN",2)
        state=peer.get("/v1/game/state").json()
        self.assertEqual(state["me"]["hp"],8)
        self.assertEqual(state["battle"]["currentActorId"],self.player)
        self.assertEqual((balance(self.client), balance(peer)), (-2, 0))
        issue(peer,"SURRENDER",3)
        self.assertEqual(len(self.client.get("/v1/game/state").json()["battle"]["votes"]),1)
        self.assertEqual(issue(self.client,"SURRENDER",3)["result"],"SURRENDER")

    def world_encounter_pair(self):
        from datetime import datetime, timedelta
        from psycopg.types.json import Jsonb
        from app.costume_policy import policy
        from app.domain import world_season
        from app.postgres_game_world import initialize

        peer, name = self.coop_pair()
        today = datetime.now(world_season.SEOUL)
        monday = (today - timedelta(days=today.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        series, outfits = policy()
        scope = dict(worldId="race", worldSeasonId="first", worldSeasonStartsAt=int(monday.timestamp()),
                     worldSeasonPolicyVersion=1)
        series = dict(series, serviceStatus="OPEN", **scope)
        for module in ("app.costume_policy", "app.application.costumes"):
            self.enterContext(patch(module + ".policy", return_value=(series, outfits)))
        channel = "ow:race:first:" + name
        with connect() as db:
            world = db.execute("SELECT data FROM game.channels WHERE id=%s", (name,)).fetchone()["data"]
            world["parties"] = {}
            initialize(db, {name: world})
            owners = db.execute("SELECT id,data FROM game.players WHERE channel=%s", (name,)).fetchall()
            self.assertEqual(len(owners), 2)
            for owner in owners:
                pid = str(uuid4())
                data = dict(owner["data"], openWorldOnly=True, playMode="WORLD_STORY", **scope)
                data.pop("partyId")
                db.execute("""UPDATE game.players SET data=(data-'partyId')||jsonb_build_object(
                    'fp',70,'fpUpdatedAt',extract(epoch FROM clock_timestamp()),'fpLoginDate',NULL)
                    WHERE id=%s""", (owner["id"],))
                db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)", (pid,channel,Jsonb(data)))
                db.execute("""INSERT INTO game.story_characters(owner_id,season_id,player_id,selected)
                    VALUES (%s,'@world',%s,true)""", (owner["id"],pid))
                db.execute("UPDATE game.cognito_players SET open_world_player_id=%s WHERE player_id=%s",
                           (pid,owner["id"]))

        return peer, name, channel

    def test_world_hardening(self):
        _, _, channel = self.world_encounter_pair()
        with connect() as db:
            db.execute("""UPDATE game.channels SET data=jsonb_set(data,'{monsters,0,worldMutation}','"harden"')
                          WHERE id=%s""", (channel,))
        state = self.client.get("/v1/game/state").json()
        self.assertEqual(state["monsters"][0]["worldMutation"], "harden")
        positions = dict(ally=[dict(column=1, row=0)], enemy=[dict(column=2, row=0)])
        with patch("app.postgres_game_combat.select_battle_positions", return_value=positions):
            bid = self.coop_request(self.client, "encounters/reserve", monsterId="m")["battleId"]
        for _ in range(2):
            battle = self.client.get("/v1/game/state").json()["battle"]
            self.assertEqual(battle["units"][1]["worldMutation"], "harden")
            self.assertNotIn("hardeningSpent", battle["units"][1])
        with patch("app.postgres_game_combat.roll_attack_damage", return_value=10):
            self.coop_request(self.client, "battle/commands",
                              action=dict(type="ATTACK", battleId=bid, turnId=1, targetId="enemy-0"))
        with connect() as db:
            saved = db.execute("SELECT data FROM game.battles WHERE id=%s", (bid,)).fetchone()["data"]
            metrics = db.execute("SELECT data FROM game.channels WHERE id=%s", (channel,)).fetchone()["data"]["mutationMetricsV1"]
        self.assertEqual((metrics["battles"], metrics["activations"]), (1, 1))
        self.assertTrue(saved["units"][1]["hardeningSpent"])
        self.assertEqual(saved["worldFinishes"]["enemy-0"]["damage"], 7)

    def test_world_stance(self):
        self.world_encounter_pair()
        bid = self.coop_request(self.client, "encounters/reserve", monsterId="m")["battleId"]
        initial = self.client.get("/v1/game/state").json()
        first = initial["battle"]["tactics"]["stanceOptions"][0]
        self.coop_request(self.client, "battle/commands",
                          action=dict(type="STANCE", battleId=bid, turnId=1, actionId=first["actionId"], endTurn=False))
        current = self.client.get("/v1/game/state").json()
        battle = current["battle"]
        self.assertEqual(current["me"]["fp"], initial["me"]["fp"])
        self.assertEqual(battle["turnId"], 1)
        self.assertEqual(battle["tactics"]["stance"], "offense")
        self.assertEqual(battle["tactics"]["stanceOptions"], [])
        self.assertEqual(battle["log"][-1]["apAfter"], first["apAfter"])

    def test_world_preserve_strike(self):
        self.world_encounter_pair()
        budget = self.client.get("/v1/game/equipment").json()["actionPoints"]["worldAttackBudget"]
        self.assertEqual((budget["basic"]["cost"], budget["preserve"]["cost"], budget["gramsPerAp"]), (3, 4, 10000))
        positions = dict(ally=[dict(column=1, row=0)], enemy=[dict(column=2, row=0)])
        with patch("app.postgres_game_combat.select_battle_positions", return_value=positions):
            bid = self.coop_request(self.client, "encounters/reserve", monsterId="m")["battleId"]
        with connect() as db:
            db.execute("""UPDATE game.battles SET data=jsonb_set(jsonb_set(data,'{units,0,ap}','4'),
                          '{units,0,maxAp}','4') WHERE id=%s""", (bid,))
        battle = self.client.get("/v1/game/state").json()["battle"]
        strike = battle["tactics"]["preserveStrike"]
        self.assertEqual((strike["apCost"], strike["preservation"]), (4, "normal"))
        with patch("app.postgres_game_combat.roll_attack_damage", return_value=5):
            result = self.coop_request(self.client, "battle/commands", action=dict(
                type="ATTACK", battleId=bid, turnId=1, targetId="enemy-0", actionId=strike["actionId"]))
        self.assertEqual(result["result"], "WIN")
        with connect() as db:
            saved = db.execute("SELECT data FROM game.battles WHERE id=%s", (bid,)).fetchone()["data"]
        self.assertEqual(saved["worldFinishes"]["enemy-0"]["actionId"], "preserve_strike")
        self.assertEqual(saved["lootRolls"][0]["preservation"], "normal")

    def test_world_direct_drop(self):
        """실제 전투 생성 이후 스킬 잠금이 생겨도 해부 판정과 개체별 표본을 유지한다."""
        _, _, channel = self.world_encounter_pair()
        with connect() as db:
            pid = db.execute("SELECT player_id FROM game.story_characters WHERE owner_id=%s AND selected",
                             (self.player,)).fetchone()["player_id"]
            db.execute("""UPDATE game.players SET data=jsonb_set(data,'{skills,monster_dissection}','4')
                WHERE id=%s AND channel=%s""", (pid,channel))
        positions = dict(ally=[dict(column=1,row=0)], enemy=[dict(column=2,row=0)])
        with patch("app.postgres_game_combat.select_battle_positions", return_value=positions):
            bid = self.coop_request(self.client, "encounters/reserve", monsterId="m")["battleId"]
        with connect() as db:
            db.execute("""UPDATE game.players SET data=jsonb_set(data,'{skillUseLocks}','{"monster_dissection":true}')
                WHERE id=%s""", (pid,))
        from app import rule_codes
        from app.rule_errors import RuleError

        state = self.client.get("/v1/game/state").json()["battle"]
        self.assertNotIn("damageRandom", state)
        path = "/v1/game/battle/commands"
        body = dict(requestId=str(uuid4()), expectedVersion=state["version"],
                    action=dict(type="ATTACK", battleId=bid, turnId=1, targetId="enemy-0"))
        attempts = []

        def fail_after_grant(db, player, field, monster, battle, outcome, result, now):
            original_grant(db, player, field, monster, battle, outcome, result, now)
            attempts.append(battle["lootRolls"])
            raise RuleError(rule_codes.INVALID_BATTLE, "정산 롤백 시험")

        from app.application.battle_turn import grant_result as original_grant
        with patch("app.postgres_game_combat.roll_attack_damage", return_value=5):
            with patch("app.application.battle_turn.grant_result", side_effect=fail_after_grant):
                self.assertEqual(self.client.post(path, json=body).status_code, 409)
            with connect() as db:
                self.assertIsNone(db.execute("SELECT 1 FROM game.rewards WHERE battle=%s", (bid,)).fetchone())
            response = self.client.post(path, json=body)
            self.assertEqual(response.status_code, 200, response.text[:300])
            result = response.json()
            self.assertEqual(self.client.post(path, json=body).json(), result)
        self.assertEqual(result["result"], "WIN")
        with connect() as db:
            battle = db.execute("SELECT data FROM game.battles WHERE id=%s", (bid,)).fetchone()["data"]
            saved = db.execute("SELECT data FROM game.players WHERE id=%s", (pid,)).fetchone()["data"]
        self.assertEqual(attempts, [battle["lootRolls"]])
        self.assertEqual(battle["dissectionSnapshot"]["operatorId"], pid)
        self.assertEqual(battle["worldFinishes"]["enemy-0"]["attackerId"], pid)
        batch, = saved["rawMaterialBatches"]["timber"]
        self.assertEqual((batch["preservation"], batch["direct"], batch["itemSequences"]), ("intact",True,[1,2,3]))
        evidence = saved["worldResearchEvidence"]["blob"]
        self.assertEqual(set(evidence), {"engagement","kill","sample","undamaged","required","version","receivedMaterials"})
        self.assertEqual(evidence["sample"]["battleId"], bid)
        self.assertEqual(evidence["required"], ["observation","engagement","kill","sample"])
        self.assertEqual(evidence["receivedMaterials"]["timber"]["battleId"], bid)
        self.assertEqual(evidence["version"], 1)

    def test_world_substitute_quality(self):
        from app.postgres_game_achievements import settle_battle
        from psycopg.types.json import Jsonb

        self.world_encounter_pair()
        with connect() as db:
            row = db.execute("""SELECT p.id,p.data FROM game.players p JOIN game.story_characters s
                ON s.player_id=p.id WHERE s.owner_id=%s AND selected""", (self.player,)).fetchone()
            data = row["data"]
            first = dict(id=str(uuid4()), units=[dict(side="enemy", appearance="slime", hp=0)], skillUses={})
            settle_battle(data, row["id"], first, channel_jobs.database_time(db))
            data["skills"]["monster_dissection"] = 4
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(data), row["id"]))
        path = "/v1/game/substitute-hunts"
        body = dict(requestId=str(uuid4()), expectedVersion=data["version"], encounterId="passive")
        with patch("app.postgres_game_combat.loot", return_value=dict(materials=[dict(materialId="hide", quantity=2)])) as loot:
            response = self.client.post(path, json=body)
            self.assertEqual(response.status_code, 200, response.text[:300])
            self.assertEqual(self.client.post(path, json=body).json(), response.json())
            loot.assert_called_once()
        bag = self.client.get("/v1/game/equipment").json()["bag"]
        item = next(entry for entry in bag["items"] if entry["id"] == "hide")
        legacy, hunted = item["rawBatches"]
        self.assertEqual(legacy["preservation"], "unrecorded")
        self.assertEqual((hunted["source"], hunted["preservation"], hunted["quantity"]),
                         ("substituteHunt", "intact", 2))

    def test_world_material_race(self):
        """같은 가죽 전량을 매각·정제에 동시에 요청해 한 거래만 잔고에 반영하는지 확인한다."""
        from threading import Barrier
        from psycopg.types.json import Jsonb
        from app.postgres_game_world import initialize
        from app.domain import world_season

        self.world_encounter_pair()
        # 두 견적이 동시에 유효하도록 시험 지도에서만 시설 입구를 겹친다.
        entrance = dict(column=12, row=13)
        self.client.app.state.fields["iseulon"] = dict(facilities=[
            dict(facilityId="iseulon-guild", entrance=entrance),
            dict(facilityId="iseulon-workshop", entrance=entrance)])
        with connect() as db:
            initialize(db, dict(iseulon=dict(mapDefinitionId="iseulon", version=0, status="OPEN", monsters=[])))
            pid = db.execute("SELECT player_id FROM game.story_characters WHERE owner_id=%s AND selected",
                             (self.player,)).fetchone()["player_id"]
            citizen = dict(playerId=pid, cityId="iseulon", source="initial", startsAt=0, expiresAt=4102444800)
            from app.domain import raw_stock
            stock = dict(position=entrance, citizenships=[citizen], openWorldOnly=True, coins=100)
            raw_stock.credit(stock, "hide", 2, raw_stock.PARCEL, "gift")
            raw_stock.credit(stock, "hide", 5, raw_stock.BATTLE, "hunt")
            protected, reserved = stock["rawMaterialBatches"]["hide"]
            protected["protected"] = True
            reserved["reservedQuantity"] = 1
            before = db.execute("UPDATE game.players SET channel=%s,data=data||%s WHERE id=%s RETURNING data",
                                ("ow:race:first:iseulon", Jsonb(stock), pid)).fetchone()["data"]
        protection = "/v1/game/materials/protection"
        for flag in (False, True):
            inventory = self.client.get("/v1/game/equipment").json()
            hide = next(item for item in inventory["bag"]["items"] if item["id"] == "hide")
            batch = next(row for row in hide["rawBatches"] if row["batchId"] == protected["batchId"])
            self.assertNotIn("sourceId", batch)
            change = dict(requestId=str(uuid4()), expectedVersion=inventory["playerVersion"], materialId="hide",
                          batchId=batch["batchId"], batchVersion=batch["version"], quantity=2, protected=flag)
            applied = self.client.post(protection, json=change)
            self.assertEqual(applied.status_code, 200, applied.text[:250])
            self.assertEqual(self.client.post(protection, json=change).json(), applied.json())
            stale = dict(change, requestId=str(uuid4()), expectedVersion=applied.json()["version"], protected=not flag)
            self.assertEqual(self.client.post(protection, json=stale).status_code, 409)
        with connect() as db:
            before = db.execute("SELECT data FROM game.players WHERE id=%s", (pid,)).fetchone()["data"]
        protected["version"] += 2
        guild = "/v1/game/guilds/iseulon-guild/"
        workshop = "/v1/game/workshops/iseulon-workshop/"
        # 세션이 살아 있어도 다른 시즌으로 교체되면 시설 조회에서 이전 재고를 보내지 않는다.
        from app.costume_policy import policy
        series, _ = policy()
        with patch.dict(series, worldSeasonId="second"):
            for path in (guild+"materials", guild+"material-quote?materialId=hide&quantity=4",
                         workshop+"refining-quote?collectionId=hide&grade=low&quantity=2"):
                denied = self.client.get(path)
                self.assertEqual(denied.status_code, 403, denied.text[:250])
                self.assertEqual(denied.json()["code"], "WORLD_UNAVAILABLE")
        quote = self.client.get(guild+"material-quote", params=dict(materialId="hide", quantity=4)).json()
        sale = {k:quote[k] for k in ("materialId", "quantity", "policyVersion", "unitPriceP")}
        refine = dict(collectionId="hide", grade="low", quantity=2)
        estimate = self.client.get(workshop+"refining-quote", params=refine).json()
        self.assertEqual(estimate["quote"]["inputQuantity"], 4)
        self.assertEqual(estimate["quote"]["ownedQuantity"], 4)
        item = self.client.get(guild+"materials").json()["items"][0]
        self.assertEqual((item["quantity"], item["totalQuantity"]), (4, 7))
        locked, free = item["rawBatches"]
        selection = dict(batchId=free["batchId"], version=free["version"], source=free["source"])
        for invalid in (dict(selection, version=10), dict(selection, source="parcel"),
                        dict(batchId=locked["batchId"], version=locked["version"], source=locked["source"])):
            wrong = dict(sale, quantity=1, rawBatch=invalid, requestId=str(uuid4()), expectedVersion=before["version"])
            rejected = self.client.post(guild+"material-sales", json=wrong)
            self.assertEqual(rejected.json()["code"], "STATE_CHANGED", rejected.text[:250])
        sale["rawBatch"] = selection
        refine["quoteToken"] = estimate["quoteToken"]
        gate = Barrier(2)

        def submit(entry):
            path, args = entry
            body = dict(args, requestId=str(uuid4()), expectedVersion=before["version"])
            gate.wait(timeout=10)
            return path, body, self.client.post(path, json=body)

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(submit, [(guild+"material-sales", sale), (workshop+"refining-contracts", refine)]))
        self.assertCountEqual([r.status_code for _,_,r in results], [200,409], [r.text[:250] for _,_,r in results])
        winner, loser = sorted(results, key=lambda result: result[2].status_code)
        self.assertEqual(loser[2].json()["code"], "STALE_STATE")
        path, body, accepted = winner
        remaining = self.client.get(guild+"materials").json()
        self.assertNotIn("hide", [row["materialId"] for row in remaining["items"]])
        blocked, = remaining["unavailableMaterials"]
        self.assertEqual((blocked["materialId"], blocked["quantity"], blocked["totalQuantity"]), ("hide", 0, 3))
        self.assertNotIn("unitPriceP", blocked)
        self.assertEqual(sum(row["reservedQuantity"] for row in blocked["rawBatches"]), 1)
        sold = path == guild+"material-sales"
        end = world_season.schedule(before)["endsAt"]
        with patch("app.application.item_operations.database_time", return_value=end):
            self.assertEqual(self.client.post(path, json=body).json(), accepted.json())
            new = dict(body, requestId=str(uuid4()), expectedVersion=before["version"]+1)
            self.assertEqual(self.client.post(path, json=new).json()["code"], "WORLD_SEASON_CLOSED")
        with connect() as db:
            after = db.execute("SELECT data FROM game.players WHERE id=%s", (pid,)).fetchone()["data"]
            sales = db.execute("SELECT id FROM game.guild_material_sales WHERE owner_player_id=%s", (pid,)).fetchall()
            orders = db.execute("SELECT id FROM game.refining_contracts WHERE owner_player_id=%s", (pid,)).fetchall()
        self.assertEqual((len(sales), len(orders)), (1,0) if sold else (0,1))
        self.assertEqual(after["version"], before["version"]+1)
        self.assertEqual(after["materials"]["hide"], 3)
        self.assertEqual(after["rawMaterialBatches"]["hide"], [protected, dict(reserved, quantity=1, version=2)])
        self.assertEqual(raw_stock.available(after, "hide"), 0)
        delta = quote["totalPriceP"] if sold else -estimate["quote"]["costP"]
        self.assertEqual(after["coins"], before["coins"]+delta)

    def test_world_guild_loan_combat(self):
        """두 계정의 스토리 캐릭터를 제외하고 현 시즌 모집에서 전투 정산까지 확인한다."""
        from psycopg.types.json import Jsonb
        from app.postgres_game_world import initialize

        peer, name, channel = self.world_encounter_pair()
        entrance = dict(column=12, row=13)
        self.client.app.state.fields["iseulon"] = dict(
            facilities=[dict(facilityId="iseulon-guild", entrance=entrance)])
        with connect() as db:
            initialize(db, dict(iseulon=dict(mapDefinitionId="iseulon", version=0, status="OPEN", monsters=[])))
            rows = db.execute("""SELECT p.id,s.owner_id FROM game.players p
                JOIN game.story_characters s ON s.player_id=p.id WHERE p.channel=%s""", (channel,)).fetchall()
            for row in rows:
                pid = row["id"]
                citizenship = dict(playerId=pid, cityId="iseulon", source="initial", startsAt=0, expiresAt=4102444800)
                db.execute("UPDATE game.players SET channel=%s,data=data||%s WHERE id=%s",
                           ("ow:race:first:iseulon", Jsonb(dict(position=entrance, citizenships=[citizenship])), pid))
                db.execute("""INSERT INTO game.guild_recruitments(owner_player_id,city_id,registered_at)
                    VALUES (%s,'iseulon',1)""", (row["owner_id"],))
            source = next(row for row in rows if row["owner_id"] != self.player)

        def clear_recruitments():
            ids = [row[key] for row in rows for key in ("id", "owner_id")]
            with connect() as db:
                db.execute("DELETE FROM game.guild_recruitments WHERE owner_player_id=ANY(%s)", (ids,))

        self.addCleanup(clear_recruitments)
        guild = "/v2/game/guilds/iseulon-guild/"
        reg = peer.post("/v1/game/guilds/iseulon-guild/registration", json=dict(registered=True, expectedVersion=0))
        self.assertEqual(reg.status_code, 200, reg.text[:250])
        candidates = self.client.get(guild+"party-candidates")
        self.assertEqual(candidates.status_code, 200, candidates.text[:250])
        self.assertEqual([r["playerId"] for r in candidates.json()["entries"]], [source["id"]])
        path = guild+"party-members"
        for row in rows:
            invalid = dict(playerId=row["owner_id"], requestId=str(uuid4()), expectedVersion=0)
            denied = self.client.post(path, json=invalid)
            self.assertEqual(denied.json()["code"], "PARTY_CANDIDATE_UNAVAILABLE", denied.text[:250])
        order = dict(playerId=source["id"], requestId=str(uuid4()), expectedVersion=0)
        from app.domain.world_season import DURATION
        equipment_id = str(uuid4())
        with connect() as db:
            db.execute("""INSERT INTO game.world_seasons
                SELECT world_id,'previous',starts_at-%s,starts_at,policy_version,start_year-1,1
                FROM game.world_seasons WHERE world_id='race' AND season_id='first'
                ON CONFLICT DO NOTHING""", (DURATION,))
            db.execute("""INSERT INTO game.equipment_instances
                (id,owner_player_id,definition_id,definition_version,definition_snapshot,current_durability,
                 max_durability,created_at,equipped_slot,origin_contract_id)
                VALUES (%s,%s,'leather-vest',1,'{}',12,20,1,'body',%s)""",
                (equipment_id, source["id"], str(uuid4())))
            db.execute("""INSERT INTO game.world_equipment_transfers
                VALUES (%s,'race','previous','first',%s,2)""", (equipment_id, source["id"]))
        self.assertEqual(self.client.get(guild+"party-candidates").json()["entries"], [])
        denied = self.client.post(path, json=order)
        self.assertEqual(denied.json()["code"], "PARTY_CANDIDATE_UNAVAILABLE", denied.text[:250])
        with connect() as db:
            db.execute("UPDATE game.equipment_instances SET equipped_slot=NULL WHERE id=%s", (equipment_id,))
        available, = self.client.get(guild+"party-candidates").json()["entries"]
        self.assertEqual((available["playerId"], available["status"]), (source["id"], "AVAILABLE"))
        added = self.client.post(path, json=order)
        self.assertEqual(added.status_code, 200, added.text[:250])
        self.assert_equivalent_response(added.json(), self.client.post(path, json=order).json())
        loan = added.json()["receipt"]["loanId"]
        with connect() as db:
            db.execute("UPDATE game.equipment_instances SET equipped_slot='body' WHERE id=%s", (equipment_id,))
        existing, = self.client.get(guild+"party-candidates").json()["entries"]
        self.assertEqual(existing["status"], "ALREADY_BORROWED")
        with connect() as db:
            contract = db.execute("SELECT snapshot FROM game.player_loans WHERE id=%s", (loan,)).fetchone()
            self.assertEqual(contract["snapshot"]["loanScope"], dict(worldId="race", worldSeasonId="first"))
            # 길드에서 계약한 편성을 유지한 채 시험용 조우 옆에 진행자를 배치한다.
            db.execute("""UPDATE game.players SET channel=%s,data=data||%s WHERE id=(
                SELECT player_id FROM game.story_characters WHERE owner_id=%s AND selected)""",
                (channel, Jsonb(dict(position=dict(column=1,row=0))), self.player))
        # 지원자가 첫 행동에 적을 공격하고 재료 세 개를 모두 받도록 배치와 분배를 고정한다.
        cells = [dict(column=x, row=0) for x in range(3)]
        with patch("app.postgres_game_support.select_battle_positions",
                   return_value=dict(ally=cells[:2], enemy=cells[2:])):
            bid = self.coop_request(self.client, "encounters/reserve", monsterId="m")["battleId"]
        state = self.client.get("/v1/game/state").json()
        self.assertEqual(state["battle"]["units"][1]["name"], "peer")
        with patch("app.postgres_game_combat.roll_attack_damage", return_value=10), patch(
                "app.application.party_rewards.settlement_draw", return_value=lambda scale: 0):
            result = self.coop_request(self.client, "battle/commands",
                                       action=dict(type="END_TURN", battleId=bid, turnId=1))
        self.assertEqual(result["result"], "WIN")
        for client, expected in ((self.client, 69), (peer, 70)):
            self.assertEqual(client.get("/v1/game/state").json()["me"]["fp"], expected)

        with connect() as db:
            rewards = db.execute("SELECT materials FROM game.account_rewards WHERE owner_id=%s",
                                 (source["owner_id"],)).fetchall()
            self.assertEqual(rewards, [dict(materials=[dict(materialId="timber", quantity=3)])])

        root = "/v1/accounts/me/rewards"
        inbox = peer.get(root).json()
        reward, = inbox["entries"]
        self.assertNotIn(bid, str(inbox))
        claim = root+"/"+reward["id"]+"/claim"
        with connect() as db:
            db.execute("UPDATE game.story_characters SET selected=false WHERE player_id=%s", (source["id"],))
        self.assertEqual(peer.get(root).json()["entries"], [])
        self.assertEqual(peer.post(claim).status_code, 404)
        self.assertEqual(peer.post(root+"/claim-all").json()["claimedCount"], 0)
        with connect() as db:
            db.execute("UPDATE game.story_characters SET selected=true WHERE player_id=%s", (source["id"],))
        received = peer.post(claim)
        self.assertEqual(received.status_code, 200, received.text[:300])
        self.assertEqual(peer.post(claim).json(), received.json())
        with connect() as db:
            saved = db.execute("SELECT data FROM game.players WHERE id=%s", (source["id"],)).fetchone()["data"]
            batch, = saved["rawMaterialBatches"]["timber"]
            self.assertEqual((batch["source"],batch["battleId"],batch["itemSequences"]), ("supportReward",bid,[1,2,3]))
            self.assertEqual((batch["direct"], batch["preservation"]), (False,"damaged"))
            self.assertNotIn("worldResearchEvidence", saved)
            self.assertIsNone(db.execute("SELECT raw_origins FROM game.account_rewards WHERE id=%s",
                                         (reward["id"],)).fetchone()["raw_origins"])

    def test_world_encounter_race(self):
        """같은 몬스터를 노린 두 계정 중 전투가 시작된 계정만 첫 턴 비용을 낸다."""
        from threading import Barrier

        peer, name, channel = self.world_encounter_pair()
        clients = (self.client, peer)
        gate = Barrier(2)
        path = "/v1/game/encounters/reserve"

        def reserve(client):
            body = dict(requestId=str(uuid4()), expectedVersion=0, monsterId="m")
            gate.wait(timeout=10)
            return body, client.post(path, json=body)

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(reserve, clients))
        self.assertCountEqual([r.status_code for _,r in results], [200,409],
                              [r.text[:250] for _,r in results])
        for client, (body, response) in zip(clients, results):
            won = response.status_code == 200
            if won:
                self.assertEqual(client.post(path, json=body).json(), response.json())
            else:
                self.assertEqual(response.json()["code"], "ENCOUNTER_BUSY")
            state = client.get("/v1/game/state").json()
            self.assertEqual(state["me"]["fp"], 69 if won else 70)
            self.assertEqual(bool(state["battle"]), won)
        with connect() as db:
            battles = db.execute("SELECT id FROM game.battles WHERE channel=%s", (channel,)).fetchall()
            self.assertEqual(len(battles), 1)
            balances = db.execute("SELECT data->'fp' AS fp FROM game.players WHERE channel=%s", (name,)).fetchall()
            self.assertCountEqual([r["fp"] for r in balances], [69,70])

    def test_coop_concurrent_reservation_and_lost_connection(self):
        from app.postgres_game_stream import consume, delivery
        peer,_=self.coop_pair()
        url="/v1/game/encounters/reserve"
        request=dict(requestId=str(uuid4()),expectedVersion=0,monsterId="m")
        with ThreadPoolExecutor(2) as pool:
            replies=list(pool.map(lambda _:self.client.post(url,json=request),range(2)))
        self.assertEqual([r.status_code for r in replies],[200,200])
        self.assertEqual(replies[0].json(),replies[1].json())
        rid=replies[0].json()["reservationId"]
        with connect() as db:
            db.execute("DELETE FROM game.tickets WHERE player=%s",(self.player,))
        ready=dict(requestId=str(uuid4()),expectedVersion=1,reservationId=rid)
        self.assertEqual(peer.post("/v1/game/encounters/ready",json=ready).status_code,409)
        delivery(consume(self.client.post("/v1/realtime/tickets").json()["ticket"]),None,None)
        self.assertEqual(peer.post("/v1/game/encounters/ready",json=ready).status_code,200)

    def test_season_party_finishes_with_next_actor_and_single_reward(self):
        from app.application import season_battles
        from app.postgres_game_world import initialize
        from psycopg.types.json import Jsonb

        peer, original = self.coop_pair()
        with connect() as db:
            db.execute("""UPDATE game.players SET data=data||jsonb_build_object('worldSourceStory',
                        CASE WHEN id=%s THEN 'trace' ELSE 'saenyeok' END) WHERE channel=%s""",
                       (self.player, original))
        members = peer.get("/v1/game/state").json()["members"]
        self.assertCountEqual([row["worldSourceStory"] for row in members], ["trace", "saenyeok"])
        rid = self.coop_request(self.client, "encounters/reserve", monsterId="m")["reservationId"]
        bid = self.coop_request(peer, "encounters/ready", reservationId=rid)["battleId"]
        for client in (self.client, peer):
            units = client.get("/v1/game/state").json()["battle"]["units"]
            allies = [unit for unit in units if unit["side"] == "ally"]
            self.assertCountEqual([unit["worldSourceStory"] for unit in allies], ["trace", "saenyeok"])
            self.assertFalse(any(unit.get("storyCompanion") for unit in allies))
            self.coop_request(client, "battle/commands", action=dict(type="READY", battleId=bid, turnId=1))
        self.coop_request(self.client, "battle/commands", action=dict(type="END_TURN", battleId=bid, turnId=1))
        channel = "ow:sample:first:" + original
        scope = dict(worldId="sample", worldSeasonId="first", worldSeasonStartsAt=313200,
                     worldSeasonPolicyVersion=1, openWorldOnly=True, playMode="WORLD_STORY")
        with connect() as db:
            world = db.execute("SELECT data FROM game.channels WHERE id=%s", (original,)).fetchone()["data"]
            initialize(db, {channel: world})
            db.execute("UPDATE game.players SET channel=%s,data=data||%s WHERE channel=%s",
                       (channel, Jsonb(scope), original))
            db.execute("""INSERT INTO game.story_characters(owner_id,season_id,player_id)
                          SELECT id,'@world',id FROM game.players WHERE channel=%s""", (channel,))
            db.execute("UPDATE game.battles SET channel=%s,data=data||%s WHERE id=%s",
                       (channel, Jsonb(dict(channel=channel)), bid))
        with worker_connection() as db:
            row = next(r for r in season_battles.pending(db, 20000000) if r["id"] == bid)
            with self.assertLogs(level="ERROR"), db.transaction():
                self.assertFalse(season_battles.advance(db, {}, row))
            held = db.execute("SELECT data FROM game.players WHERE channel=%s", (channel,)).fetchall()
            self.assertEqual(len(held), 2)
            leader_hold, peer_hold = [r["data"]["worldBattleHold"] for r in held]
            self.assertEqual(leader_hold, peer_hold)
            self.assertEqual(leader_hold["battleId"], bid)
        with connect() as admin:
            self.assertIsNone(admin.execute("SELECT 1 FROM game.rewards WHERE battle=%s", (bid,)).fetchone())
        # 다른 참가자 저장 뒤 마지막 행동자 저장이 실패해도 두 사람의 보류를 모두 보존한다.
        with (worker_connection() as db, patch("app.postgres_game_combat.roll_attack_damage", return_value=5),
              patch.object(season_battles, "database_time", return_value=leader_hold["retryAt"]),
              patch.object(season_battles, "save_progress", side_effect=RuntimeError("rollback")),
              self.assertRaisesRegex(RuntimeError, "rollback"), db.transaction()):
            season_battles.advance(db, self.client.app.state.fields, row)
        with connect() as admin:
            rolled_back = admin.execute("SELECT data FROM game.players WHERE channel=%s", (channel,)).fetchall()
            self.assertCountEqual(rolled_back, held)
            self.assertIsNone(admin.execute("SELECT 1 FROM game.rewards WHERE battle=%s", (bid,)).fetchone())
        with (worker_connection() as db, patch("app.postgres_game_combat.roll_attack_damage", return_value=5),
              patch.object(season_battles, "database_time", return_value=leader_hold["retryAt"])):
            self.assertEqual(season_battles.tick(db, self.client.app.state.fields), 1)
            self.assertEqual(season_battles.tick(db, self.client.app.state.fields), 0)
        with connect() as db:
            recovered = db.execute("SELECT data FROM game.players WHERE channel=%s", (channel,)).fetchall()
            self.assertEqual(len(recovered), 2)
            for member in recovered:
                self.assertNotIn("worldBattleHold", member["data"])
            rows = db.execute("SELECT coins FROM game.rewards WHERE battle=%s ORDER BY coins", (bid,)).fetchall()
            self.assertEqual([row["coins"] for row in rows], [1, 2])

            evidence = db.execute(
                "SELECT player_id FROM game.world_season_evidence WHERE goal='victories' AND source_id=%s",
                (bid,)).fetchall()
            other = db.execute("SELECT id FROM game.players WHERE channel=%s AND id<>%s",
                               (channel, self.player)).fetchone()
            self.assertEqual(evidence, [dict(player_id=other["id"])])

            usage = db.execute("SELECT player_id FROM game.world_equipment_use WHERE battle_id=%s",
                               (bid,)).fetchall()
            self.assertEqual(usage, [dict(player_id=other["id"])])

    def test_season_cancels_pending_encounters_before_normal_deadline(self):
        from app.postgres_game_coop import expire
        peer, channel = self.coop_pair()
        for prepare in (False, True):
            rid = self.coop_request(self.client, "encounters/reserve", monsterId="m")["reservationId"]
            if prepare:
                bid = self.coop_request(peer, "encounters/ready", reservationId=rid)["battleId"]
            with connect() as db:
                db.execute("UPDATE game.channels SET data=jsonb_set(data,'{worldSeasonEndsAt}','1') WHERE id=%s",
                           (channel,))
            with worker_connection() as db, db.transaction():
                expire(db)
                expire(db)
            with connect() as db:
                world = db.execute("SELECT data FROM game.channels WHERE id=%s", (channel,)).fetchone()["data"]
                self.assertFalse(world["reservations"])
                self.assertEqual(world["monsters"][0]["state"], "AVAILABLE")
                if prepare:
                    battle = db.execute("SELECT data FROM game.battles WHERE id=%s", (bid,)).fetchone()["data"]
                    self.assertEqual(battle["result"], "PREPARATION_FAILED")
                    self.assertIsNone(db.execute("SELECT 1 FROM game.rewards WHERE battle=%s", (bid,)).fetchone())

    def test_coop_cancel_and_expiry(self):
        from app.postgres_game_coop import expire
        peer,channel=self.coop_pair()
        reserve=lambda:self.coop_request(self.client,"encounters/reserve",monsterId="m")["reservationId"]
        self.coop_request(peer,"encounters/cancel",reservationId=reserve())
        rid=reserve()
        with connect() as db:
            db.execute("UPDATE game.channels SET data=jsonb_set(data,%s,'0') WHERE id=%s",
                       (["reservations",rid,"deadline"],channel))
        with worker_connection() as db,db.transaction():
            expire(db)
        self.assertEqual(peer.get("/v1/game/state").json()["me"]["mode"],"FIELD")
        bid=self.coop_request(peer,"encounters/ready",reservationId=reserve())["battleId"]
        with connect() as db:
            db.execute("UPDATE game.battles SET data=jsonb_set(data,'{preparationDeadline}','0') WHERE id=%s",(bid,))
        with worker_connection() as db,db.transaction():
            expire(db)
        for client in (self.client,peer):
            state=client.get("/v1/game/state").json()
            self.assertEqual(state["me"]["mode"],"FIELD")
            self.assertIsNone(state["battle"])
            self.assertEqual(state["monsters"][0]["state"],"AVAILABLE")
            self.assertEqual(state["me"].get("fp", 0), 0)

        # 준비 만료 후 같은 조우를 다시 열어 마지막 준비와 다음 진행자 턴의 비용을 구분한다.
        bid = self.coop_request(peer, "encounters/ready", reservationId=reserve())["battleId"]

        def balances():
            return tuple(client.get("/v1/game/state").json()["me"].get("fp", 0)
                         for client in (self.client, peer))

        def act(client, kind, turn):
            action = dict(type=kind, turnId=turn, battleId=bid)
            self.coop_request(client, "battle/commands", action=action)

        act(self.client, "READY", 1)
        self.assertEqual(balances(), (0, 0))
        act(peer, "READY", 1)
        self.assertEqual(balances(), (-1, 0))
        act(self.client, "END_TURN", 1)
        self.assertEqual(balances(), (-1, 0))
        with patch("app.postgres_game_combat.roll_attack_damage", return_value=2):
            act(peer, "END_TURN", 2)
        self.assertEqual(balances(), (-2, 0))

    def test_party_management(self):
        from psycopg.types.json import Jsonb
        self.workshop_player()
        party_id = str(uuid4())
        creds = dict(login_name=uuid4().hex, password=uuid4().hex)
        with connect() as db:
            other = create_account(db, **creds)
            row = db.execute("SELECT channel,data FROM game.players WHERE id=%s",(self.player,)).fetchone()
            channel = row["channel"]
            members = [self.player, other, str(uuid4())]
            party = dict(id=party_id,leader=self.player,members=members,internal="hidden")
            world = dict(parties={party_id:party}, invitations=[dict(partyId=party_id)],
                         reservations={"test":dict(members=members,monsterId="one")},
                         monsters=[dict(id="one",state="RESERVED")])
            db.execute("UPDATE game.channels SET data=data||%s WHERE id=%s",(Jsonb(world),channel))
            data = dict(row["data"],partyId=party_id,mode="RESERVED",position=dict(column=1,row=2))
            db.execute("UPDATE game.players SET data=%s WHERE id=%s",(Jsonb(data),self.player))
            for member in members[1:]:
                db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)",(member,channel,Jsonb(data)))
        peer = TestClient(self.client.app)
        self.addCleanup(peer.close)
        login = peer.post("/v1/auth/community/login",json=creds).json()
        peer.headers["Authorization"] = "Bearer "+login["access_token"]
        url = "/v1/game/party/commands"
        def cmd(action,version=0,**kw):
            return dict(requestId=str(uuid4()),expectedVersion=version,action=action,**kw)
        for action in ("CREATE","ACCEPT","INVITE"):
            self.assertEqual(self.client.post(url,json=cmd(action)).status_code,409)
        self.assertEqual(peer.post(url,json=cmd("DISBAND")).status_code,409)
        self.assertEqual(self.client.post(url,json=cmd("KICK",targetId=self.player)).status_code,409)
        with connect() as db:
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",(Jsonb(dict(mode="SETTLING")),other))
        self.assertEqual(self.client.post(url,json=cmd("LEAVE")).status_code,409)
        with connect() as db:
            db.execute("UPDATE game.players SET data=%s WHERE id=%s",(Jsonb(data),other))
        kick = cmd("KICK",targetId=members[2])
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _:self.client.post(url,json=kick).json(),range(2)))
        self.assert_equivalent_response(results[0],results[1])
        state = results[0]["state"]
        self.assertEqual({m["id"] for m in state["members"]},set(members[:2]))
        self.assertEqual(state["party"],dict(id=party_id,leader=self.player,members=members[:2]))
        self.assertEqual(state["me"]["mode"],"FIELD")
        self.assertEqual(state["monsters"][0]["state"],"AVAILABLE")
        self.assertEqual(self.client.post(url,json=dict(kick,action="DISBAND")).status_code,409)
        self.assertEqual(self.client.post(url,json=cmd("LEAVE")).status_code,409)
        self.assertIsNone(self.client.post(url,json=cmd("LEAVE",1)).json()["state"]["party"])
        self.assertEqual(peer.get("/v1/game/state").json()["party"]["leader"],other)
        self.assertIsNone(peer.post(url,json=cmd("DISBAND",2)).json()["state"]["party"])
        with connect() as db:
            saved = db.execute("SELECT data FROM game.channels WHERE id=%s",(channel,)).fetchone()["data"]
            self.assertFalse(saved["parties"] or saved["reservations"] or saved["invitations"])
            self.assertIsNone(db.execute("SELECT data FROM game.players WHERE id=%s",(members[2],)).fetchone()["data"]["partyId"])

    def test_borrowed_party_removal(self):
        from psycopg.types.json import Jsonb
        self.workshop_player()
        loan, keep = str(uuid4()), str(uuid4())
        with connect() as db:
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                       (Jsonb(dict(borrowedPartyLoanIds=[loan,keep])),self.player))
            db.execute("""INSERT INTO game.player_loans(id,source_player_id,owner_account_id,
                borrower_account_id,request_id,snapshot,started_at,expires_at)
                VALUES (%s,'guest','guest',%s,%s,'{}',1,100)""",(loan,self.player,str(uuid4())))
        body = dict(requestId=str(uuid4()),expectedVersion=0)
        url = "/v1/game/borrowed-party/"+loan+"/remove"
        lookup = "/v1/game/borrowed-party-results/"+body["requestId"]
        self.assertEqual(self.client.get(lookup).status_code,404)
        self.assertEqual(self.client.post(url,json=dict(body,expectedVersion=1)).status_code,409)
        removed = self.client.post(url,json=body)
        self.assertEqual(removed.status_code,200,removed.text)
        self.assertEqual(removed.json()["state"]["me"]["borrowedPartyLoanIds"],[keep])
        self.assert_equivalent_response(self.client.post(url,json=body).json(),removed.json())
        self.assertEqual(self.client.post(url.replace(loan,keep),json=body).status_code,409)
        self.login()
        self.assertEqual(self.client.get(lookup).json(),removed.json()["receipt"])
        creds = dict(login_name=uuid4().hex,password=uuid4().hex)
        with connect() as db:
            self.assertEqual(db.execute("SELECT expires_at FROM game.player_loans WHERE id=%s",(loan,)).fetchone()["expires_at"],100)
            other = create_account(db,**creds)
            db.execute("""INSERT INTO game.players(id,channel,data)
                SELECT %s,channel,data FROM game.players WHERE id=%s""",(other,self.player))
        self.credentials = creds
        self.login()
        self.assertEqual(self.client.get(lookup).status_code,404)

    def workshop_player(self):
        from app.postgres_game_world import initialize
        from psycopg.types.json import Jsonb
        channel = "shop-"+uuid4().hex
        data = dict(mode="FIELD", name="visitor", achievementSeasonId="first", version=0, coins=100,
                    attributes=dict(body=1), hp=4, materials={"hide":8, "protein-jelly":4,"grain":2})
        with connect() as db:
            initialize(db,{channel:dict(mapDefinitionId=channel, version=0, status="OPEN", monsters=[])})
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)",(self.player,channel,Jsonb(data)))
        self.shop = "/v1/game/workshops/community/"
        self.gear = "/v1/game/equipment"

    def test_missing_battle_format(self):
        _, bid = self.open_borrowed_combat(terrain=True)
        state = "/v1/game/state"
        initial = self.client.get(state).json()["battle"]
        path = "/v1/game/battle/commands"
        move = dict(type="MOVE", battleId=bid, turnId=1, endTurn=False, position=dict(column=2, row=0))
        body = dict(requestId=str(uuid4()), expectedVersion=0, action=move)
        with connect() as db:
            original = db.execute("UPDATE game.battles SET data=data-'format' WHERE id=%s RETURNING data",
                                  (bid,)).fetchone()["data"]
        self.assertEqual(self.client.get(state).json()["battle"], initial)
        self.assertEqual(self.client.post(path, json=dict(body, expectedVersion=1)).status_code, 409)
        with connect() as db:
            self.assertEqual(db.execute("SELECT data FROM game.battles WHERE id=%s", (bid,)).fetchone()["data"], original)
        from psycopg.types.json import Jsonb
        for changes in (dict(format="unknown"), dict(participants=["other"]), dict(version=7),
                        dict(damageRandom={}), dict(monsterInstanceId="other"), dict(drops={})):
            damaged = original | changes
            with connect() as db:
                db.execute("UPDATE game.battles SET data=%s WHERE id=%s", (Jsonb(damaged), bid))
            self.assertEqual(self.client.get(state).status_code, 409, changes)
            self.assertEqual(self.client.post(path, json=body).status_code, 409)
            with connect() as db:
                self.assertEqual(db.execute("SELECT data FROM game.battles WHERE id=%s", (bid,)).fetchone()["data"], damaged)
        with connect() as db:
            db.execute("UPDATE game.battles SET data=%s WHERE id=%s", (Jsonb(original), bid))
        result = self.client.post(path, json=body)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json(), self.client.post(path, json=body).json())
        with connect() as db:
            saved = db.execute("SELECT data FROM game.battles WHERE id=%s", (bid,)).fetchone()["data"]
        self.assertEqual((saved["version"], saved["format"]), (1, "solo-field-1"))
        for key in ("drops", "damageRandom", "participants", "monsterInstanceId"):
            self.assertEqual(saved[key], original[key])

    def test_missing_auto_format(self):
        from app.postgres_game_auto import tick_auto
        _, bid = self.enable_auto()
        self.due_auto(bid)
        with connect() as db:
            original = db.execute("UPDATE game.battles SET data=data-'format' WHERE id=%s RETURNING data",
                                  (bid,)).fetchone()["data"]
            db.execute("UPDATE game.battles SET data=data-'damageRandom' WHERE id=%s", (bid,))
        with worker_connection() as db:
            self.assertEqual(tick_auto(db, self.client.app.state.fields), 0)
        from psycopg.types.json import Jsonb
        with connect() as db:
            damaged = db.execute("SELECT data FROM game.battles WHERE id=%s", (bid,)).fetchone()["data"]
            self.assertEqual(damaged, {k:v for k,v in original.items() if k != "damageRandom"})
            db.execute("UPDATE game.battles SET data=%s WHERE id=%s", (Jsonb(original), bid))
        with worker_connection() as db, patch("app.postgres_game_tactics.roll_attack_damage", return_value=2):
            self.assertEqual(tick_auto(db, self.client.app.state.fields), 1)
        self.assertEqual(self.client.get("/v1/game/state").json()["battle"]["version"], 2)

        stop = dict(battleId=bid, type="AUTO_PLAY", turnId=1, enabled=False)
        response = self.client.post("/v1/game/battle/commands", json=dict(
            expectedVersion=2, requestId=str(uuid4()), action=stop))
        self.assertEqual(response.status_code, 200, response.text[:200])

    def test_missing_contract_evidence(self):
        from psycopg.types.json import Jsonb
        self.workshop_player()
        params = dict(collectionId="hide", grade="low", quantity=1)
        quote = self.client.get(self.shop+"refining-quote", params=params).json()
        url = self.shop+"refining-contracts"
        body = dict(params, expectedVersion=0, requestId=str(uuid4()), quoteToken=quote["quoteToken"])
        order = self.client.post(url, json=body).json()
        cid = order["contractId"]
        claim = url+"/"+cid+"/claim"
        with connect() as db:
            original = db.execute("SELECT quote FROM game.refining_contracts WHERE id=%s", (cid,)).fetchone()["quote"]
            before = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
        from app.postgres_game_workshop import claim as collect, contracts
        from app.rule_errors import RuleError
        other = str(uuid4())
        with api_connection() as db:
            self.assertEqual(contracts(db, other, True, order["readyAt"]), [])
            with self.assertRaises(RuleError) as denied:
                collect(db, dict(id=other, data={}), "refining", cid, order["readyAt"])
            self.assertEqual(denied.exception.status, 404)
        original.pop("format")
        for changes in (dict(outputId="other"), dict(quantity=2), dict(format="future"), dict(costP=0), dict(kind="craft")):
            damaged = original | changes
            with connect() as db:
                db.execute("UPDATE game.refining_contracts SET quote=%s WHERE id=%s", (Jsonb(damaged), cid))
            entry = self.client.get(url).json()["contracts"][0]
            self.assertEqual(entry["status"], "CONTRACT_REVIEW_REQUIRED")
            self.assertFalse(entry["ready"])
            result = self.client.post(claim, json=dict(expectedVersion=1))
            self.assertEqual(result.status_code, 409)
            self.assertIn("CONTRACT_REVIEW_REQUIRED", result.text)
            with connect() as db:
                row = db.execute("SELECT quote,claimed_at FROM game.refining_contracts WHERE id=%s", (cid,)).fetchone()
                self.assertEqual(row, dict(quote=damaged, claimed_at=None))
                self.assertEqual(db.execute("SELECT data FROM game.players WHERE id=%s",
                                            (self.player,)).fetchone()["data"], before)

        with connect() as db:
            db.execute("UPDATE game.refining_contracts SET quote=%s WHERE id=%s", (Jsonb(original), cid))
            db.execute("DELETE FROM game.commands WHERE player=%s AND request_id=%s", (self.player, body["requestId"]))
        with patch("app.application.item_operations.database_time", return_value=order["readyAt"]+1):
            self.assertIn("CONTRACT_REVIEW_REQUIRED", self.client.post(claim, json=dict(expectedVersion=1)).text)
        with connect() as db:
            self.assertEqual(db.execute("SELECT data FROM game.players WHERE id=%s",
                                        (self.player,)).fetchone()["data"], before)

    def test_missing_contract_format(self):
        self.legacy_orders = True
        self.check_workshop_loadout()

    def test_missing_weapon_reference(self):
        from app.postgres_game_inventory import entry, wear_weapon
        from app.rule_errors import RuleError
        self.workshop_player()
        battle = dict(id=str(uuid4()), equipmentWearPolicy=dict(chanceBasisPoints=10000, loss=1))
        with connect() as db:
            iid = self.equipped_weapon(db, battle["id"])["id"]
        for index, missing in enumerate(("instanceId", "stateVersion")):
            with worker_connection() as db:
                row = db.execute("SELECT * FROM game.equipment_instances WHERE id=%s", (iid,)).fetchone()
                weapon = entry(row)
                weapon.pop(missing)
                player = dict(id=self.player, data=dict(equipmentLoadout=dict(slots=dict(main_hand=weapon))))
                with self.assertRaises(RuleError):
                    wear_weapon(db, dict(player, id=str(uuid4())), battle, 2)
                weapon["currentDurability"] += 1
                with self.assertRaises(RuleError):
                    wear_weapon(db, player, battle, 2)
                weapon["currentDurability"] -= 1
                wear_weapon(db, player, battle, 3)
                actual = player["data"]["equipmentLoadout"]["slots"]["main_hand"]
                self.assertEqual((actual["instanceId"], actual["stateVersion"], actual["currentDurability"]),
                                 (iid, 2+index, 54-index))
        with connect() as db:
            self.assertEqual(db.execute("SELECT count(*) AS n FROM game.equipment_history WHERE instance_id=%s",
                                        (iid,)).fetchone()["n"], 3)

    def make_item(self, params, table, **extra):
        prefix = "refining-" if table=="refining_contracts" else ""
        quote = self.client.get(self.shop+prefix+"quote",params=params)
        self.assertEqual(quote.status_code,200,quote.text)
        body = dict(params,requestId=str(uuid4()),expectedVersion=quote.json()["playerVersion"],
                    quoteToken=quote.json()["quoteToken"],**extra)
        url = self.shop+prefix+"contracts"
        self.assertEqual(self.client.post(url,json=dict(body,quoteToken="0"*64)).status_code,409)
        order = self.client.post(url,json=body)
        self.assertEqual(order.status_code,200,order.text)
        self.assertEqual(self.client.post(url,json=body).json(),order.json())
        cid = order.json()["contractId"]
        self.assertEqual(self.client.get(url).json()["contracts"][0]["contractId"],cid)
        data = dict(expectedVersion=body["expectedVersion"]+1)
        if not prefix:
            data["kind"] = params["kind"]
        claim = url+"/"+cid+"/claim"
        self.assertEqual(self.client.post(claim,json=data).status_code,409)
        if getattr(self, "legacy_orders", False):
            with connect() as db:
                db.execute(f"UPDATE game.{table} SET quote=quote-'format' WHERE id=%s", (cid,))
            self.assertEqual(self.client.get(url).json()["contracts"][0]["contractId"], cid)
            with patch("app.application.item_operations.database_time", return_value=order.json()["readyAt"]+1):
                with ThreadPoolExecutor(2) as pool:
                    results = list(pool.map(lambda _: self.client.post(claim,json=data), range(2)))
            self.assertEqual(results[0].status_code, 200, results[0].text)
            self.assertEqual(results[0].json(), results[1].json())
            self.assertEqual(self.client.get(url).json()["contracts"], [])
            return results[0].json()
        with connect() as db:
            db.execute(f"UPDATE game.{table} SET started_at=1,ready_at=2 WHERE id=%s",(cid,))
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.client.post(claim,json=data), range(2)))
        self.assertEqual(results[0].status_code,200,results[0].text)
        self.assertEqual(results[0].json(),results[1].json())
        self.assertEqual(self.client.get(url).json()["contracts"],[])
        return results[0].json()

    def test_garam_arrival_reward(self):
        self.check_garam_arrival_reward(replay=False)

    def test_garam_arrival_replay(self):
        self.check_garam_arrival_reward(replay=True)

    def check_garam_arrival_reward(self, *, replay):
        """빈 시험 DB에서만 도착과 재시도, 같은 요청 재전송을 검사한다."""
        from app.map_asset_source import MAP_ASSET_ROOT_DIRECTORY
        from app.postgres_game_world import initialize, load_worlds
        from app.postgres_game_story import release
        from app.story_engine import start_story_playback
        from psycopg.types.json import Jsonb

        if not MAP_ASSET_ROOT_DIRECTORY.is_dir():
            self.skipTest("필드 맵을 사용하는 도착 보상 검사")
        fields = {}
        worlds = load_worlds(fields)
        self.client.app.state.fields = fields
        self.enterContext(patch("app.runtime_fields.runtime_fields", return_value=fields))
        scene = "CS-GARAM-SC0018"
        state = start_story_playback(release()[1][scene], scene)
        data = dict(
            mode="FIELD", name="visitor", achievementSeasonId="initial", version=0, coins=12,
            position=dict(column=20, row=16), lastMapId="reed-crossing", attributes=dict(body=7),
            hp=40, fp=20, fpUpdatedAt=0, fpLoginDate=None,
            garamPlayback=dict(sceneId=scene, checkpoint=state.save_story_checkpoint()),
        )
        if replay:
            data["developerStoryCheckpoint"] = {}
        with connect() as db:
            self.assertEqual(db.info.dbname, "world_test")
            initialize(db, worlds)
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,'reed-crossing',%s)",
                       (self.player, Jsonb(data)))

        path = "/v1/game/story/prologue"

        def submit(command):
            response = self.client.post(path, json=command)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()["state"]["me"]

        player = self.client.get("/v1/game/state").json()["me"]
        step = player["storyPrologue"]
        command = dict(expectedVersion=player["version"], requestId=str(uuid4()),
                       action=step["action"], stepRequestId=step["requestId"])
        if not replay:
            self.assertEqual(step["arrivalReward"], dict(moneyP=1, alreadyClaimed=False))
            stale = dict(command, requestId=str(uuid4()), stepRequestId=None)
            self.assertEqual(self.client.post(path, json=stale).status_code, 409)
        arrived = submit(command)
        self.assertEqual(arrived["storyPrologue"]["stepId"], "step-02")
        self.assertEqual(arrived["coins"], 12)
        self.assertEqual(submit(command)["version"], arrived["version"])
        if replay:
            self.assertNotIn("arrivalReward", step)
            self.assertFalse(arrived.get("storyPendingRewards"))
            with connect() as db:
                self.assertIsNone(db.execute("SELECT 1 FROM game.story_reward_payments WHERE player_id=%s",
                                             (self.player,)).fetchone())
            return

        self.assertEqual(arrived["storyPrologue"]["lastArrivalReward"]["status"], "PENDING")
        self.assertEqual(len(arrived["storyPendingRewards"]), 1)
        self.login()
        resumed = self.client.get("/v1/game/state").json()["me"]
        self.assertEqual(resumed["storyPendingRewards"], arrived["storyPendingRewards"])
        retry = dict(expectedVersion=resumed["version"], requestId=str(uuid4()), action="RETRY_STORY_REWARDS")
        waiting = submit(retry)
        self.assertEqual(waiting["storyPendingRewards"], arrived["storyPendingRewards"])
        self.assertEqual(waiting["coins"], 12)
        with connect() as db:
            self.assertEqual(db.info.dbname, "world_test")
            db.execute("""
                INSERT INTO game.story_reward_issuance_approvals VALUES
                    ('fixture-approval','merchant-guild-union','fixture',1,'test',1,NULL);
                INSERT INTO game.story_reward_issuances VALUES ('fixture-issue','fixture-approval',1,2);
                INSERT INTO game.story_reward_allocations VALUES
                    ('fixture-allocation','adventurer-guild-story',1,'fixture-approval','fixture-issue','test',3);
                UPDATE game.story_reward_budgets SET balance_p=1 WHERE budget_id='adventurer-guild-story'
            """)
        payment = dict(retry, expectedVersion=waiting["version"], requestId=str(uuid4()))
        paid = submit(payment)
        self.assertEqual(paid["coins"], 13)
        self.assertFalse(paid.get("storyPendingRewards"))
        self.assertEqual(paid["storyPrologue"]["lastArrivalReward"]["status"], "PAID")
        self.assertEqual(submit(payment)["version"], paid["version"])
        repeated = submit(dict(retry, expectedVersion=paid["version"], requestId=str(uuid4())))
        self.assertEqual(repeated["coins"], 13)
        with connect() as db:
            budget = db.execute("SELECT balance_p FROM game.story_reward_budgets WHERE budget_id='adventurer-guild-story'")
            self.assertEqual(budget.fetchone()["balance_p"], 0)
            payments = db.execute("SELECT status FROM game.story_reward_payments WHERE player_id=%s", (self.player,))
            self.assertEqual(payments.fetchall(), [{"status": "PAID"}])

    def test_workshop_loadout(self):
        self.check_workshop_loadout()

    def check_workshop_loadout(self):
        from app.postgres_game_combat import player_stats
        self.workshop_player()
        self.make_item(dict(collectionId="hide",grade="low",quantity=4),"refining_contracts")
        refined = self.client.get(self.gear+"?includeRefining=true").json()["bag"]
        self.assertEqual(refined["capacityG"],20000)
        self.assertIn("tanned-leather-low",[i["id"] for i in refined["items"]])
        acquired = self.make_item(dict(kind="craft",targetId="leather-vest"),"equipment_craft_contracts")
        iid = acquired["instanceId"]
        self.login()
        inventory = self.client.get(self.gear).json()
        self.assertEqual(len(inventory["items"]),1)
        self.assertEqual(inventory["items"][0]["instanceId"],iid)
        loadout = dict(requestId=str(uuid4()),slot="body",expectedVersion=4,instanceId=iid,expectedInstanceVersion=1)
        url = self.gear+"/loadout"
        self.assertEqual(self.client.post(url,json=dict(loadout,slot="feet")).status_code,422)
        self.assertEqual(self.client.post(url,json=dict(loadout,slot="accessory_4")).status_code,409)
        self.assertEqual(self.client.post(url,json=dict(loadout,expectedInstanceVersion=2)).status_code,409)
        self.assertEqual(self.client.post(url,json=loadout).status_code,200)
        self.assertEqual(self.client.get(self.gear).json()["slots"]["body"]["stateVersion"],2)
        with connect() as db:
            data = db.execute("SELECT data FROM game.players WHERE id=%s",(self.player,)).fetchone()["data"]
            self.assertEqual(player_stats(data)[1],2)
            self.assertEqual(data["coins"],82)
            self.assertNotIn("hide",data["materials"])
            self.assertEqual(data["refinedMaterials"],{})
        self.assertEqual(self.client.post(url,json=dict(loadout,requestId=str(uuid4()),expectedVersion=5,
                         instanceId=None,expectedInstanceVersion=None)).status_code,200)
        with connect() as db:
            db.execute("UPDATE game.equipment_instances SET current_durability=50 WHERE id=%s",(iid,))
        self.make_item(dict(kind="repair",targetId=iid),"equipment_repair_contracts",expectedInstanceVersion=3)
        history_path = self.gear+"/"+iid+"/history"
        page = self.client.get(history_path).json()
        history = page["events"]
        self.assertIsNone(page["nextBefore"])
        self.assertEqual([row["kind"] for row in page["items"]], [row["eventKind"] for row in history])
        self.assertIsNone(page["items"][-1]["before"])
        self.assertEqual(page["items"][0]["after"]["currentDurability"], 59)
        self.assertEqual(self.client.get(history_path+"?before=0").status_code, 422)
        with patch("app.application.inventory_queries.HISTORY_PAGE_SIZE", 2):
            first = self.client.get(history_path).json()
            second = self.client.get(history_path, params={"before": first["nextBefore"]}).json()
            self.assertEqual(first["items"] + second["items"], page["items"][:4])
        self.assertEqual([e["eventKind"] for e in history],
                         ["REPAIRED","REPAIR_RESERVED","UNEQUIPPED","EQUIPPED","ACQUIRED"])
        self.assertEqual(self.client.get(self.gear).json()["items"][0]["currentDurability"],59)
        with connect() as db:
            self.credentials = dict(login_name=uuid4().hex,password=uuid4().hex)
            self.player = create_account(db, **self.credentials)
        self.workshop_player()
        self.login()
        self.assertEqual(self.client.get(self.gear+"/"+iid+"/history").status_code,404)
        self.assertEqual(self.client.post(url,json=dict(loadout,expectedVersion=0,expectedInstanceVersion=5)).status_code,404)

    def test_workshop_consumable_batches(self):
        from psycopg.types.json import Jsonb
        self.workshop_player()
        batch = dict(batchId="ration", quantity=1, productionResult=dict(productId="gel-ration",
                     usage="consumable", itemLevel=1, performanceVersion=1,
                     performance=dict(restoration_hp_value=2), quality=dict(numerator=1, denominator=1)))
        with connect() as db:
            db.execute("UPDATE game.players SET data=data || %s WHERE id=%s",
                       (Jsonb(dict(position=dict(row=4,column=5),productionBatches=[batch],
                                   consumables={"trail-chalk":1})),self.player))
        def me():
            return self.client.get("/v1/game/state").json()["me"]
        before = me()
        item = next(i for i in before["bag"]["items"] if i.get("batchId") == "ration")
        self.assertNotIn("quality",item)
        self.assertEqual(item["useAction"]["restorationHp"],2)
        for version,key in enumerate([item["id"],"trail-chalk"]):
            body = dict(expectedVersion=version,itemId=key,requestId=str(uuid4()))
            for _ in range(2):
                result = self.client.post("/v1/game/consumables/use",json=body)
                self.assertEqual(result.status_code,200,result.text)
        after = me()
        self.assertEqual(after["hp"],before["hp"]+2)
        self.assertEqual([m["kind"] for m in after["personalMarkers"]],["ROUTE"])
        self.assertFalse(any(i["kind"]=="consumable" for i in after["bag"]["items"]))

    def test_workshop_consumable(self):
        self.workshop_player()
        self.make_item(dict(collectionId="protein-jelly",grade="low",quantity=2),"refining_contracts")
        self.make_item(dict(collectionId="grain",grade="low",quantity=1),"refining_contracts")
        self.make_item(dict(kind="consumable",targetId="gel-ration"),"consumable_craft_contracts")
        state = self.client.get("/v1/game/state").json()
        self.assertEqual({r["id"]:r["quantity"] for r in state["me"]["bag"]["items"]},{"hide":8,"gel-ration":1})
        cmd = dict(expectedVersion=6,requestId=str(uuid4()),itemId="gel-ration")
        url = "/v1/game/consumables/use"
        self.assertEqual(self.client.post(url,json=cmd).status_code,200)
        self.assertEqual(self.client.post(url,json=cmd).status_code,200)
        state = self.client.get("/v1/game/state").json()
        self.assertEqual(state["me"]["hp"],7)
        self.assertEqual({r["id"]:r["quantity"] for r in state["me"]["bag"]["items"]},{"hide":8})
        self.assertEqual(self.client.post(url,json=dict(cmd,requestId=str(uuid4()),expectedVersion=7)).status_code,409)

    def test_garam_first_login(self):
        from app.map_asset_source import MAP_ASSET_ROOT_DIRECTORY
        from app.postgres_game_world import load_worlds
        from psycopg.types.json import Jsonb
        if not MAP_ASSET_ROOT_DIRECTORY.is_dir():
            self.skipTest("공개 맵 에셋 필요")
        maps = {}
        worlds = load_worlds(maps)
        self.client.app.state.fields = maps
        # snapshot은 앱 상태와 별도로 맵을 읽는다. 테스트에서 로드한 동일한 판본을 사용한다.
        self.enterContext(patch("app.runtime_fields.runtime_fields", return_value=maps))
        with connect() as db:
            channel = "zgaram1"
            db.execute("INSERT INTO game.channels(id,data) VALUES (%s,%s)", (channel, Jsonb(worlds["meadow"])))
            db.execute("INSERT INTO game.channel_directory(channel_id,map_definition_id,address) VALUES (%s,'meadow',%s)",
                       (channel, channel))
        self.assertEqual(self.client.get("/v1/game/state").json()["code"], "PLAYER_REQUIRED")

        def command(path, version, **args):
            response = self.client.post(path, json=dict(requestId=str(uuid4()), expectedVersion=version, **args))
            self.assertEqual(response.status_code, 200, response.text[:200])
            return response.json()["state"]["me"]

        me = command("/v2/players/me", 0, nickname="초행자")
        self.assertEqual(me["nickname"], "초행자")
        self.assertEqual(me["protagonistNames"]["ko"], "가람")
        me = command("/v1/world/enter", me["version"])
        self.assertEqual(me["mode"], "FIELD")
        self.assertEqual(me["storyPrologue"]["sceneId"], "opening")
        meadow = self.client.get("/v1/game/state").json()["map"]
        self.assertEqual(meadow["id"], "meadow")
        self.assertEqual(meadow["terrainMovementVersion"], 2)
        self.assertEqual(len(meadow["elevations"]), meadow["rows"])
        self.assertTrue(all(len(row) == meadow["columns"] for row in meadow["elevations"]))
        self.assertGreater(max(map(max, meadow["elevations"])), 0)
        self.assertTrue(meadow["cliffOverrides"])
        self.assertTrue(any(obj["kind"] == "ward-tower" for obj in meadow["objects"]))
        self.assertTrue(any("billboardPlacementAnchor" in obj and "displayHeight" in obj
                            for obj in meadow["objects"]))
        seen = set()
        for _ in range(24):
            step = me["storyPrologue"]
            seen.add(step["op"])
            if step["op"] == "choice":
                self.assertEqual([o["id"] for o in step["options"]], ["HOLD_CARGO", "RETIE_ROPE"])
                break
            if step["op"] == "say":
                self.assertFalse(me["storyProloguePending"])
                self.assertIn("유나", step["fieldStage"]["cast"])
                self.assertTrue(step["illustration"]["url"])
                if step["actor"] == "유나":
                    self.assertIn("yuna-face-v1", step["speakerPortrait"])
                    self.assertEqual(self.client.get(step["speakerPortrait"]).status_code, 200)
            me = command("/v1/game/story/prologue", me["version"], action=step["action"], stepRequestId=step["requestId"])
        else:
            self.fail("첫 선택지에 도달하지 못했습니다.")
        self.assertTrue({"show", "say", "motion"} <= seen)
        me = command("/v1/game/story/prologue", me["version"], action="HOLD_CARGO", stepRequestId=step["requestId"])
        self.login()
        self.assertEqual(self.client.get("/v1/game/state").json()["me"]["storyPrologue"], me["storyPrologue"])

    def test_story_result_win(self):
        self.check_story_result("WIN")

    def test_story_result_lose(self):
        self.check_story_result("LOSE")

    def test_story_result_surrender(self):
        self.check_story_result("SURRENDER")

    def test_missing_story_format(self):
        self.check_story_result("SURRENDER", legacy=True)

    def check_story_result(self, outcome, legacy=False):
        from app.map_asset_source import MAP_ASSET_ROOT_DIRECTORY
        from app.postgres_game_world import initialize, load_worlds
        from app.postgres_game_story import release
        from app.story_engine import start_story_playback, advance_story_playback
        from psycopg.types.json import Jsonb
        if not MAP_ASSET_ROOT_DIRECTORY.is_dir():
            self.skipTest("공개 맵 에셋 필요")
        scene = "CS-GARAM-SC0003"
        graph = release()[1][scene]
        playback = start_story_playback(graph, scene)
        while graph.steps[playback.step_id]["op"] != "battle":
            playback = advance_story_playback(graph, playback, request_id=playback.current_request_id,
                                               event="continue")
        maps = {}
        worlds = load_worlds(maps)
        self.client.app.state.fields = maps
        data = dict(mode="FIELD", name="hero", achievementSeasonId="initial", version=0, coins=12,
                    position=dict(column=17, row=9), attributes=dict(body=10), hp=10, fp=20,
                    fpUpdatedAt=0, fpLoginDate=None,
                    garamPlayback=dict(sceneId=scene, checkpoint=playback.save_story_checkpoint()))
        with connect() as db:
            initialize(db, worlds)
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,'meadow',%s)",
                       (self.player, Jsonb(data)))
        opened = self.client.post("/v1/game/story/prologue", json=dict(
            expectedVersion=0, requestId=str(uuid4()), action="BATTLE", stepRequestId=playback.current_request_id))
        self.assertEqual(opened.status_code, 200, opened.text[:300])
        bid = opened.json()["battleId"]
        # 오래 경과한 20 FP는 먼저 상한에 닿고 스토리 첫 턴에 1 FP만 빠진다.
        self.assertEqual(opened.json()["state"]["me"]["fp"], 999)
        if legacy:
            with connect() as db:
                db.execute("UPDATE game.battles SET data=data-'format' WHERE id=%s", (bid,))
            state = self.client.get("/v1/game/state")
            self.assertEqual(state.status_code, 200, state.text[:300])
            self.assertEqual(state.json()["battle"]["id"], bid)
            cmd = dict(expectedVersion=0, requestId=str(uuid4()),
                       action=dict(battleId=bid, turnId=1, type="SURRENDER"))
            response = self.client.post("/v1/game/battle/commands", json=cmd)
            self.assertEqual(response.status_code, 200, response.text[:300])
            self.assertEqual(response.json()["state"]["lastResult"]["storySceneId"], scene)
            self.assertEqual(self.client.post("/v1/game/battle/commands", json=cmd).json(), response.json())
            return
        # 일회용 DB에서 양측이 한 번에 공격 가능한 거리와 체력으로 맞춘다.
        with connect() as db:
            battle = db.execute("SELECT data FROM game.battles WHERE id=%s", (bid,)).fetchone()["data"]
            hero, enemy = battle["units"]
            enemy.pop("combatSkillPolicy", None)
            enemy.update(position=dict(column=hero["position"]["column"]+1, row=hero["position"]["row"]),
                         hp=1, ap=4, attack=20)
            hero.update(hp=1, ap=4)
            db.execute("UPDATE game.battles SET data=%s WHERE id=%s", (Jsonb(battle), bid))
        action = dict(battleId=bid, turnId=1, type={"WIN":"ATTACK", "LOSE":"END_TURN",
                                                  "SURRENDER":"SURRENDER"}[outcome])
        if outcome == "WIN":
            action["targetId"] = enemy["id"]
        cmd = dict(expectedVersion=0, requestId=str(uuid4()), action=action)
        url = "/v1/game/battle/commands"
        with patch("app.postgres_game_combat.roll_attack_damage", return_value=3):
            response = self.client.post(url, json=cmd)
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertEqual(response.json()["result"], outcome)
        self.assertEqual(self.client.post(url, json=cmd).json(), response.json())
        state = response.json()["state"]
        result = state["lastResult"]
        self.assertEqual(state["me"]["fp"], 999)
        self.assertEqual(result, state["me"]["lastResult"])
        self.assertEqual((result["battleId"], result["storySceneId"]), (bid, scene))
        self.assertEqual(state["me"]["mode"], "FIELD")
        self.assertIsNone(state["battle"])
        self.assertEqual(state["me"]["storyPrologue"]["action"], "CONTINUE" if outcome=="WIN" else "BATTLE")
        if outcome == "SURRENDER":
            self.assertNotIn("finalAction", result)
        else:
            hit = result["finalAction"]["presentationHits"][0]
            self.assertTrue(hit["targetHealthDepleted"])
            self.assertEqual(hit["targetId"], enemy["id"] if outcome=="WIN" else hero["id"])
        # 구형 저장본으로 재접속해도 정산과 스토리 전이는 다시 실행하지 않는다.
        with connect() as db:
            saved = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            saved.pop("lastResultVersion")
            saved["lastResult"].pop("storySceneId")
            saved["lastResult"].pop("finalAction", None)
            db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(saved), self.player))
            ended = db.execute("SELECT data FROM game.battles WHERE id=%s", (bid,)).fetchone()["data"]
            for record in ended.get("spectatorActions", []):
                record.pop("targetHp", None)
                record.pop("targetHealthDepleted", None)
            db.execute("UPDATE game.battles SET data=%s WHERE id=%s", (Jsonb(ended), bid))
        if outcome == "WIN":
            # 최신 결과 앞에 같은 전투의 구형 정산 이벤트가 있으면 현재 스냅샷으로 복귀한다.
            resume = {key: state[key] for key in ("epoch", "cursor", "generation")}
            resume["cursor"] -= 2
            prior = dict(state, stream="field-1", cursor=state["cursor"]-1, lastResult=saved["lastResult"],
                         me=dict(state["me"], lastResult=saved["lastResult"]))
            with connect() as db:
                updated = db.execute("UPDATE game.events SET payload=%s WHERE player=%s AND epoch=%s AND seq=%s",
                                     (Jsonb(prior), self.player, prior["epoch"], prior["cursor"]))
                self.assertEqual(updated.rowcount, 1)
            ticket = self.client.post("/v1/realtime/tickets").json()["ticket"]
            with self.client.websocket_connect("/v1/realtime") as ws:
                ws.send_json(dict(ticket=ticket, protocolVersion=2, resume=resume))
                frame = ws.receive_json()
                self.assertEqual(frame["type"], "snapshot")
                self.assertEqual(frame["state"]["me"]["lastResult"], result)
        self.login()
        for _ in range(2):
            resumed = self.client.get("/v1/game/state").json()
            self.assertEqual(resumed["me"]["lastResult"], result)
            self.assertEqual(resumed["lastResult"], result)
            self.assertEqual(resumed["me"]["storyPrologue"], state["me"]["storyPrologue"])
            self.assertEqual(resumed["me"]["coins"], 12)
        with connect() as db:
            after = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()["data"]
            self.assertEqual(after["lastResult"], saved["lastResult"])
            self.assertEqual(after["garamPlayback"], saved["garamPlayback"])

    def test_story_escort_payment_and_training(self):
        """일회용 DB에서 첫 구간을 달성한 신규 캐릭터로 실제 시설 명령과 재접속을 검증한다."""
        from time import time
        from psycopg.types.json import Jsonb
        from app.application.world_entry import initial
        from app.map_asset_source import MAP_ASSET_ROOT_DIRECTORY
        from app.postgres_game_achievements import settle_battle
        from app.postgres_game_economy import refresh_prices
        from app.postgres_game_story import release
        from app.postgres_game_world import initialize, load_worlds
        from app.story_engine import StoryPlaybackState
        from copy import deepcopy

        if not MAP_ASSET_ROOT_DIRECTORY.is_dir():
            self.skipTest("공개 맵 에셋 필요")
        maps = {}
        worlds = load_worlds(maps)
        self.client.app.state.fields = maps
        scene = "CS-GARAM-SC0003"
        checkpoint = StoryPlaybackState(scene, release()[1][scene].digest, "doyunWalk", sequence=6)
        data = deepcopy(initial())
        data.update(mode="FIELD", name="가람", achievementSeasonId="initial", version=0, cpGeneral=data["cp"],
                    cpSeasonal=0, hp=10, lastMapId="meadow", position=dict(column=16, row=0),
                    garamPlayback=dict(sceneId=scene, checkpoint=checkpoint.save_story_checkpoint()),
                    materials={"protein-jelly": 1}, skillGrowthBaselines=data["skills"].copy(),
                    citizenships=[dict(playerId=self.player, cityId="iseulon", source="initial",
                                       startsAt=time()-60, expiresAt=time()+86400)])
        for species, skill in (("slime", "physical_activity"), ("reed-crawler", "longsword_technique")):
            settle_battle(data, self.player, dict(id=str(uuid4()), units=[dict(side="enemy", appearance=species, hp=0)],
                                                skillUses={self.player: {skill:1}}), time())
        with connect() as db:
            initialize(db, worlds)
            refresh_prices(db)
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,'meadow',%s)", (self.player, Jsonb(data)))

        def me():
            return self.client.get("/v1/game/state").json()["me"]

        def post(url, **args):
            body = dict(requestId=str(uuid4()), expectedVersion=me()["version"], **args)
            if "npcId" in args:
                del body["requestId"]
            response = self.client.post(url, json=body)
            self.assertEqual(response.status_code, 200, response.text[:350])
            return body

        story = "/v1/game/story/prologue"

        def confirm(expected):
            step = me()["storyPrologue"]
            self.assertEqual(step["stepId"], expected)
            return post(story, action=step["action"], stepRequestId=step["requestId"])

        def visit(x, y):
            with connect() as db:
                db.execute("UPDATE game.players SET data=jsonb_set(data,'{position}',%s) WHERE id=%s",
                           (Jsonb(dict(column=x, row=y)), self.player))

        confirm("doyunWalk")
        confirm("start")
        confirm("road")
        post("/v1/maps/transitions", connectionId="gate-north")
        paid = confirm("delivery")
        self.assertEqual(self.client.post(story, json=paid).status_code, 200)
        self.login()
        self.assertEqual(me()["coins"], 150)
        self.assertEqual(self.client.post(story, json=dict(paid, requestId=str(uuid4()),
                                                          expectedVersion=me()["version"])).status_code, 409)
        confirm("payment")
        confirm("jelly")
        visit(12, 13)
        confirm("guild")
        for action in ("accept", "complete"):
            post("/v1/game/main-events/main-guild-dissection-practice/" + action, npcId="iseulon-registrar")
        post("/v1/accounts/me/skill-cards/monster-dissection-card/use")
        self.assertEqual(me()["coins"], 151)
        confirm("training")
        confirm("lesson")
        confirm("detour")
        visit(23, 15)
        confirm("shop")
        shop = "/v1/game/bookshops/iseulon-bookshop/"
        for _ in range(2):
            post("/v2/players/me/skills", skill="literacy")
        cards = self.client.get(shop+"skill-cards").json()["catalog"]
        lore = next(item for item in cards if item["cardId"] == "monster-lore-card")
        post(shop+"skill-card-purchases", **{key:lore[key] for key in ("cardId","priceP","definitionVersion")})
        post("/v1/accounts/me/skill-cards/monster-lore-card/use")
        post("/v2/players/me/skills", skill="monster_lore")
        confirm("study")
        self.login()
        player = me()
        self.assertEqual(player["coins"], 151-lore["priceP"])
        self.assertEqual(player["skills"]["monster_lore"], 1)
        self.assertEqual(player["skills"]["monster_dissection"], 0)
        self.assertEqual(player["skillGrowthBaselines"]["monster_dissection"], 0)
        self.assertEqual(player["skillGrowthBaselines"]["monster_lore"], 0)
        self.assertEqual(player["storyPrologue"]["stepId"], "rabbit")

    def complete_garam(self):
        """후속 스토리 검사에 필요한 가람편 완료 기록만 소유 계정에 채운다."""
        from psycopg.types.json import Jsonb
        from app.application.costumes import required_scenes
        from app.costume_policy import policy

        initial = policy()[0]["seasons"]["initial"]
        scenes = required_scenes(initial["storyId"], initial["sceneCount"])
        with connect() as db:
            db.execute("""UPDATE game.players SET data=jsonb_set(data, '{garamPlayback}',
                        COALESCE(data->'garamPlayback','{}'::jsonb) || %s) WHERE id=%s""",
                       (Jsonb(dict(completedScenes=scenes)), self.player))

    def test_trace_story_creation_and_cards(self):
        from app import trace_story
        from app.postgres_game_world import initialize, load_worlds
        maps = {}
        worlds = load_worlds(maps)
        self.client.app.state.fields = maps
        self.enterContext(patch("app.runtime_fields.runtime_fields", return_value=maps))
        with connect() as db:
            initialize(db, worlds)
        if not trace_story.enabled():
            self.enterContext(patch.object(trace_story, "release", return_value={
                "01.01": dict(title="A", chapter="A", lines=[dict(text="A")], next="01.11"),
                "01.11": dict(title="B", chapter="A", lines=[dict(text="B")], next="02.07"),
                "02.07": dict(title="C", chapter="B", lines=[dict(text="C")], next="02.08"),
                "02.08": dict(title="D", chapter="B", lines=[dict(text="D")]),
            }))

        def post(path, **body):
            response = self.client.post(path, json=body)
            self.assertEqual(response.status_code, 200, response.text[:500])
            return response.json()

        def select(season, **extra):
            path = "/v2/players/me/story-characters"
            roster = self.client.get(path).json()
            return post(path, fromPlayerId=roster["playerId"], generation=roster["generation"],
                        seasonId=season, mode="SEASON", **extra)["user_id"]

        def command(path, version, **body):
            return post(path, requestId=str(uuid4()), expectedVersion=version, **body)["state"]["me"]

        command("/v2/players/me", 0, nickname="first")
        # 새 계정은 가람편을 마쳐야 후속 스토리의 카드 지급까지 진행할 수 있다.
        roster_path = "/v2/players/me/story-characters"
        roster = self.client.get(roster_path).json()
        blocked = self.client.post(roster_path, json=dict(
            fromPlayerId=roster["playerId"], generation=roster["generation"],
            seasonId="trace", mode="SEASON", nickname="second",
        ))
        self.assertEqual((blocked.status_code, blocked.json()["code"]), (403, "STORY_LOCKED"))
        self.complete_garam()
        pid = select("trace", nickname="second")
        self.assertNotEqual(pid, self.player)
        me = command("/v1/world/enter", 0)
        self.assertEqual(me["skills"], {"physical_activity": 1})
        self.assertEqual(me["lastMapId"], "waterknot")
        self.assertEqual(len(self.client.get("/v1/game/equipment").json()["items"]), 3)
        path = "/v1/game/story/prologue"
        cards = "/v1/accounts/me/skill-cards"
        def place(position):
            from psycopg.types.json import Jsonb
            with connect() as db:
                db.execute("UPDATE game.players SET data=jsonb_set(data,'{position}',%s) WHERE id=%s",
                           (Jsonb(position), pid))
            return self.client.get("/v1/game/state").json()["me"]

        for _ in range(21):
            step = me["storyPrologue"]
            key = step["sceneId"]
            invalid = dict(action="CONTINUE", stepRequestId="future", expectedVersion=me["version"], requestId=str(uuid4()))
            if key == "01.01":
                self.assertEqual(self.client.post(path, json=invalid).status_code, 409)
            if step.get("traceTravel"):
                invalid.update(stepRequestId=step["requestId"])
                self.assertEqual(self.client.post(path, json=invalid).status_code, 409)
                target = step["region"]["position"].copy()
                dest = target.pop("mapId")
                if dest != me["lastMapId"]:
                    gate = next(g for g in maps[me["lastMapId"]]["connections"] if g["target"] == dest)
                    place(dict(column=gate["column"], row=gate["row"]))
                    me = command("/v1/maps/transitions", me["version"], connectionId=gate["id"])
                me = place(target)
                step = me["storyPrologue"]
                self.assertFalse(step["traceTravel"])
            me = command(path, me["version"], action=step["action"], stepRequestId=step["requestId"])
            if key not in ("01.11", "02.07"):
                continue
            skill = "monster_lore" if key == "01.11" else "scouting"
            self.assertNotIn(skill, me["skills"])
            self.login()
            stored = self.client.get(cards).json()["cards"]
            self.assertEqual(len(stored), 1)
            self.assertEqual(stored[0]["literacyRequired"], 0)
            url = cards + "/" + stored[0]["cardId"] + "/use"
            me = command(url, me["version"])
            self.assertEqual(me["skills"][skill], 1)
            self.assertEqual(self.client.get(cards).json()["cards"], [])
            if key == "02.07":
                break
        self.assertEqual(me["skills"], {"physical_activity": 1, "monster_lore": 1, "scouting": 1})
        self.assertEqual(select("initial"), self.player)
        self.assertEqual(select("trace"), pid)
        self.assertEqual(self.client.get("/v1/game/state").json()["me"]["storyPrologue"]["sceneId"], "02.08")

        if "fieldEvent" in trace_story.release()["01.01"]:
            self.assertEqual(len(me["storyPrologue"]["traceSamples"]), 1)
            with connect() as db:
                db.execute("""UPDATE game.players SET channel='white-ledge',
                    data=data || '{"lastMapId":"white-ledge","traceProgress":{"scene":"04.07"},
                    "position":{"column":18,"row":15}}'::jsonb WHERE id=%s""", (pid,))
            me = self.client.get("/v1/game/state").json()["me"]
            step = me["storyPrologue"]
            self.assertEqual(step["action"], "traceEvent:battle")
            result = post(path, requestId=str(uuid4()), expectedVersion=me["version"],
                          action=step["action"], stepRequestId=step["requestId"])
            battle = result["state"]["battle"]
            self.assertEqual(battle["units"][1]["monsterTypeId"], "ash-fox")
            post("/v1/game/battle/commands", requestId=str(uuid4()), expectedVersion=0,
                 action=dict(type="SURRENDER", battleId=battle["id"], turnId=1))
            retry = self.client.get("/v1/game/state").json()["me"]["storyPrologue"]
            self.assertEqual(retry["action"], "traceEvent:battle")

            me = self.client.get("/v1/game/state").json()["me"]
            result = post(path, requestId=str(uuid4()), expectedVersion=me["version"],
                          action=retry["action"], stepRequestId=retry["requestId"])
            battle = result["state"]["battle"]
            for _ in range(32):
                post("/v1/game/battle/commands", requestId=str(uuid4()), expectedVersion=battle["version"],
                     action=dict(type="AUTO_TURN", battleId=battle["id"], turnId=battle["turnId"]))
                state = self.client.get("/v1/game/state").json()
                if state["me"]["mode"] == "FIELD":
                    break
                battle = state["battle"]
            self.assertEqual(state["me"]["storyPrologue"]["action"], "CONTINUE")

            with connect() as db:
                db.execute("""UPDATE game.players SET channel='moonstone-flat',
                    data=data || '{"lastMapId":"moonstone-flat","traceProgress":{"scene":"07.05"},
                    "position":{"column":14,"row":15}}'::jsonb WHERE id=%s""", (pid,))
            me = self.client.get("/v1/game/state").json()["me"]
            for action in ("setup", "capture", "handover"):
                step = me["storyPrologue"]
                self.assertEqual(step["action"], "traceEvent:" + action)
                me = command(path, me["version"], action=step["action"], stepRequestId=step["requestId"])
                # 삽화가 붙은 포획·인계 장면은 행동 직후 같은 장면의 결과를 한 번 더 읽는다.
                if trace_story.pictures.CUES in trace_story.release()[step["sceneId"]]:
                    result_step = me["storyPrologue"]
                    self.assertEqual(result_step["sceneId"], step["sceneId"])
                    self.assertEqual(result_step["action"], "CONTINUE")
                    self.assertNotEqual(result_step["requestId"], step["requestId"])
                    me = command(path, me["version"], action=result_step["action"], stepRequestId=result_step["requestId"])
            self.assertEqual(me["storyPrologue"]["sceneId"], "07.08")

            # 각 결말 직전의 저장을 읽어 실제 명령, 재로그인, 중복 완료를 대조한다.
            from psycopg.types.json import Jsonb
            for branch, ending, location in (("44.01","56.12","upper-valley"),
                                             ("45.01","57.12","reed-knee"),
                                             ("46.01","58.12","white-ledge")):
                checkpoint = dict(scene=ending, choices=["07.01", "25.01", "35.01", branch])
                with connect() as db:
                    db.execute("UPDATE game.players SET channel=%s,data=data || %s WHERE id=%s",
                               (location, Jsonb(dict(lastMapId=location, traceProgress=checkpoint)), pid))
                me = self.client.get("/v1/game/state").json()["me"]
                last = dict(action="CONTINUE", stepRequestId=me["storyPrologue"]["requestId"])
                me = command(path, me["version"], **last)
                self.login()
                step = self.client.get("/v1/game/state").json()["me"]["storyPrologue"]
                self.assertEqual(step["status"], "COMPLETED")
                self.assertEqual(step["sceneId"], ending)
                self.assertEqual(step["traceJourney"]["completed"], 600)
                self.assertNotIn("requestId", step)
                self.assertEqual(self.client.post(path, json=dict(last, requestId=str(uuid4()),
                                 expectedVersion=me["version"])).status_code, 409)


    def test_trace_first_entry_equipment(self):
        from app.postgres_game_world import initialize, load_worlds
        from psycopg.types.json import Jsonb

        maps = {}
        worlds = load_worlds(maps)
        self.client.app.state.fields = maps
        self.enterContext(patch("app.runtime_fields.runtime_fields", return_value=maps))
        data = dict(mode="FIELD", name="visitor", achievementSeasonId="initial", version=0, coins=0,
                    position=dict(column=16, row=17), attributes=dict(body=10, intellect=1, spirit=1),
                    hp=55, fp=20, fpUpdatedAt=0, fpLoginDate=None, characterStoryId="garam",
                    storyRegionReview=dict(characterStoryId="trace"), skills=dict(physical_activity=1))
        with connect() as db:
            initialize(db, worlds)
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)",
                       (self.player, "moonstone-flat", Jsonb(data)))

        def enter(version):
            body = dict(requestId=str(uuid4()), expectedVersion=version)
            response = self.client.post("/v1/world/enter", json=body)
            self.assertEqual(response.status_code, 200, response.text[:300])
            self.assertEqual(self.client.post("/v1/world/enter", json=body).status_code, 200)
            return self.client.get("/v1/game/equipment").json()["items"]

        self.assertEqual(enter(0), [])
        with connect() as db:
            db.execute("""UPDATE game.players SET data=(data-'storyRegionReview')
                       || '{"characterStoryId":"trace"}'::jsonb WHERE id=%s""", (self.player,))
        denied = self.client.post("/v1/world/enter", json=dict(requestId=str(uuid4()), expectedVersion=1))
        self.assertEqual((denied.status_code, denied.json()["code"]), (403, "STORY_LOCKED"))
        self.complete_garam()
        items = enter(1)
        self.assertCountEqual([item["name"] for item in items], ["사냥용 단검", "포획용 올가미", "접이식 덫"])
        self.assertTrue(all(item["equippedSlot"] is None for item in items))
        self.assertEqual(enter(2), items)
        with connect() as db:
            row = db.execute("SELECT data FROM game.players WHERE id=%s", (self.player,)).fetchone()
            self.assertEqual(row["data"]["skills"], {"physical_activity": 1})
            self.assertEqual(db.execute("SELECT count(*) AS n FROM game.equipment_history WHERE owner_player_id=%s",
                                        (self.player,)).fetchone()["n"], 3)

    def test_story_boundary_is_bidirectional_even_with_known_gate_ids(self):
        from app.map_asset_source import MAP_ASSET_ROOT_DIRECTORY
        from app.postgres_game_world import initialize, load_worlds
        from app.story_continuation import SECOND_END
        from psycopg.types.json import Jsonb

        if not MAP_ASSET_ROOT_DIRECTORY.is_dir():
            self.skipTest("공개 맵 에셋 필요")
        maps = {}
        worlds = load_worlds(maps)
        self.client.app.state.fields = maps
        self.enterContext(patch("app.runtime_fields.runtime_fields", return_value=maps))
        with connect() as db:
            initialize(db, worlds)
        for story, origin, target, allowed in [
            ("garam", "lantern-wood", "moonstone-flat", False),
            ("trace", "moonstone-flat", "lantern-wood", False),
            ("trace", "moonstone-flat", "rope-bank", True),
        ]:
            with self.subTest(story=story, origin=origin, target=target):
                gate = next(g for g in maps[origin]["connections"] if g["target"] == target)
                data = dict(mode="FIELD", name="visitor", achievementSeasonId="initial", version=0, coins=12,
                            position=dict(column=gate["column"], row=gate["row"]), attributes=dict(body=10),
                            hp=55, fp=20, fpUpdatedAt=0, fpLoginDate=None, characterStoryId=story,
                            garamPlayback=dict(completedScenes=[SECOND_END]))
                with connect() as db:
                    db.execute("""INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)
                                  ON CONFLICT(id) DO UPDATE SET channel=excluded.channel,data=excluded.data""",
                               (self.player, origin, Jsonb(data)))
                channels = self.client.get("/v1/channels").json()
                self.assertEqual(target in {c["mapDefinitionId"] for c in channels}, allowed)
                state = self.client.get("/v1/game/state").json()
                self.assertEqual(target in {g["target"] for g in state["map"]["connections"]}, allowed)
                cmd = dict(requestId=str(uuid4()), expectedVersion=0, connectionId=gate["id"])
                response = self.client.post("/v1/maps/transitions", json=cmd)
                self.assertEqual(response.status_code, 200 if allowed else 403, response.text[:200])
                if not allowed:
                    self.assertEqual(response.json()["code"], "STORY_MAP_LOCKED")
                self.assertEqual(self.client.get("/v1/game/state").json()["channel"]["id"],
                                 target if allowed else origin)

    def test_travel_and_story(self):
        from app.map_asset_source import MAP_ASSET_ROOT_DIRECTORY
        from app.postgres_game_world import initialize, load_worlds
        from app.postgres_game_story import release
        from app.story_engine import start_story_playback, advance_story_playback
        from psycopg.types.json import Jsonb
        if not MAP_ASSET_ROOT_DIRECTORY.is_dir():
            self.skipTest("공개 맵 에셋 필요")
        maps = {}
        worlds = load_worlds(maps)
        self.client.app.state.fields = maps
        # 현재 맵과 플레이어 상태가 개발 환경 변수와 무관하게 같은 도시 원본을 읽어야 한다.
        self.enterContext(patch("app.runtime_fields.runtime_fields", return_value=maps))
        data = dict(mode="FIELD",name="visitor",achievementSeasonId="initial",version=0,coins=12,
                    position=dict(column=16,row=1),attributes=dict(body=10),hp=55,fp=20,fpUpdatedAt=0,fpLoginDate=None)
        with connect() as db:
            initialize(db,worlds)
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,'meadow',%s)",(self.player,Jsonb(data)))
        state = "/v1/game/state"
        path = "/v1/maps/transitions"
        gate = dict(requestId=str(uuid4()),expectedVersion=0,connectionId="gate-north")
        self.assertEqual(self.client.post(path,json=gate).status_code,409)
        move = dict(requestId=str(uuid4()),expectedVersion=0,position=dict(column=16,row=0))
        moved = self.client.post("/v1/game/moves",json=move)
        self.assertEqual(moved.status_code,200,moved.text)
        denied = self.client.post(path,json=dict(gate,expectedVersion=1))
        self.assertEqual(denied.status_code,403)
        self.assertEqual(denied.json()["code"],"CITY_ENTRY_PERMIT_REQUIRED")
        url = "/v1/game/guard-centers/gate-north-guard-center/traveler-permit-"
        quote = self.client.get(url+"quote").json()
        buy = dict(expectedVersion=1,requestId=str(uuid4()),policyVersion=quote["policyVersion"],
                   priceP=quote["priceP"],quotedExpiresAt=quote["expiresAt"])
        self.assertEqual(self.client.post(url+"purchases",json=dict(buy,priceP=1)).status_code,409)
        issued = self.client.post(url+"purchases",json=buy)
        self.assertEqual(issued.status_code,200,issued.text)
        self.assertEqual(self.client.post(url+"purchases",json=buy).json(),issued.json())
        gate["expectedVersion"]=2
        entered = self.client.post(path,json=gate)
        self.assertEqual(entered.status_code,200,entered.text)
        self.assertEqual(self.client.post(path,json=gate).json(),entered.json())
        self.login()
        town = self.client.get(state).json()
        self.assertEqual(town["channel"]["id"],"iseulon")
        self.assertEqual(town["epoch"],1)
        self.assertEqual(town["me"]["coins"],7)
        self.assertEqual(town["me"]["citizenshipSummary"], {"records": []})
        inventory = self.client.get("/v1/game/equipment").json()
        self.assertEqual(inventory["travelerPermitSummary"], town["me"]["travelerPermitSummary"])
        permit, = inventory["travelerPermitSummary"]["records"]
        self.assertEqual(permit["cityId"], "iseulon")
        self.assertEqual(permit["status"], "VALID")
        self.assertEqual(inventory["bag"]["unknownWeightQuantity"], 1)
        self.assertEqual(town["me"]["bag"]["unknownWeightQuantity"], 1)
        current = self.client.get("/v1/maps/current").json()
        self.assertTrue(current["facilities"])
        for key in ("buildings", "objects", "terrainRows", "elevations"):
            self.assertTrue(current[key])
            self.assertEqual(current[key], town["map"][key])
        self.assertTrue(any(b.get("npcs") for b in current["buildings"]))
        back = dict(expectedVersion=3,requestId=str(uuid4()),connectionId="iseulon-to-meadow")
        self.assertEqual(self.client.post(path,json=back).json()["position"],move["position"])
        story = "/v1/game/story/prologue"
        self.assertEqual(len(self.client.get("/v1/game/story/opening").json()["frames"]),7)
        current = self.client.get(state).json()["me"]["storyPrologue"]
        cmd = dict(expectedVersion=4,requestId=str(uuid4()),action="SHOWN",stepRequestId=current["requestId"])
        self.assertEqual(self.client.post(story,json=dict(cmd,action="victory")).status_code,409)
        result = self.client.post(story,json=cmd)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.client.post(story,json=cmd).json(),result.json())
        self.login()
        self.assertNotEqual(self.client.get(state).json()["me"]["storyPrologue"]["requestId"],cmd["stepRequestId"])
        scene="CS-GARAM-SC0003"
        graph=release()[1][scene]
        playback=start_story_playback(graph,scene)
        while graph.steps[playback.step_id]["op"]!="battle":
            playback=advance_story_playback(graph,playback,request_id=playback.current_request_id,event="continue")
        with connect() as db:
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                       (Jsonb(dict(garamPlayback=dict(sceneId=scene,checkpoint=playback.save_story_checkpoint()))),self.player))
        cmd = dict(expectedVersion=5,requestId=str(uuid4()),action="BATTLE")
        self.assertEqual(self.client.post(story,json=cmd).status_code,409)
        with connect() as db:
            db.execute("UPDATE game.players SET data=data||%s WHERE id=%s",
                       (Jsonb(dict(position=dict(column=17,row=9))),self.player))
        story_loan = self.attach_loan()
        opened = self.client.post(story,json=cmd)
        self.assertEqual(opened.status_code,200,opened.text)
        battle = self.client.get(state).json()["battle"]
        self.assertEqual(battle["id"],opened.json()["battleId"])
        self.assertIn("loan:"+story_loan,[u["id"] for u in battle["units"]])
        credentials = dict(login_name=uuid4().hex, password=uuid4().hex)
        with connect() as db:
            visitor = create_account(db, **credentials)
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,'meadow',%s)",
                       (visitor,Jsonb(dict(data,name="guest"))))
        viewer = TestClient(self.client.app)
        self.addCleanup(viewer.close)
        auth = viewer.post("/v1/auth/community/login",json=credentials).json()
        viewer.headers["Authorization"] = "Bearer " + auth["access_token"]
        watch = dict(requestId=str(uuid4()),expectedVersion=0,battleId=battle["id"],monsterId=battle["monsterId"])
        join = "/v1/game/spectating/join"
        location = self.client.get(state).json()["channel"]["id"]
        with connect() as db:
            db.execute("UPDATE game.players SET channel=%s WHERE id=%s",("other-channel",visitor))
        self.assertEqual(viewer.post(join,json=watch).status_code,409)
        with connect() as db:
            db.execute("UPDATE game.players SET channel=%s WHERE id=%s",(location,visitor))
        self.assertIn(battle["id"],[b["battleId"] for b in viewer.get(state).json()["storyBattles"]])
        self.assertEqual(viewer.post(join,json=watch).json()["state"]["spectating"]["id"],battle["id"])
        surrender = dict(expectedVersion=0,requestId=str(uuid4()),action=dict(type="SURRENDER",battleId=battle["id"],turnId=1))
        self.assertEqual(self.client.post("/v1/game/battle/commands",json=surrender).json()["result"],"SURRENDER")
        self.assertEqual(viewer.get(state).json()["me"]["spectatorResult"]["result"],"SURRENDER")
        retry = self.client.get(state).json()
        self.assertEqual(retry["lastResult"]["storySceneId"], scene)
        self.assertNotIn("finalAction", retry["lastResult"])
        self.assertEqual(retry["lastResult"]["battleId"], battle["id"])
        self.assertEqual(retry["lastResult"], retry["me"]["lastResult"])
        self.assertEqual(retry["me"]["storyPrologue"]["action"],"BATTLE")
        self.assertEqual(retry["me"]["coins"],7)
        with connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM game.rewards WHERE player=%s",(self.player,)).fetchone())
