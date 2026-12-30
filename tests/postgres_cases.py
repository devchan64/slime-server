"""scripts/test_postgres.sh가 만든 빈 DB에서만 실행한다."""
from concurrent.futures import ThreadPoolExecutor
import os
from unittest import TestCase
from unittest.mock import patch

import psycopg

from app.db import MIGRATIONS, apply_migrations, connect, migrate, worker_channel_transaction


class PostgreSQLTests(TestCase):
    @classmethod
    def setUpClass(cls):
        with connect() as db:
            if db.execute("SELECT to_regnamespace('game') AS schema").fetchone()["schema"]:
                raise RuntimeError("빈 테스트 DB가 필요합니다.")

    def setUp(self):
        self.db = connect()
        self.addCleanup(self.db.close)
        self.addCleanup(self.db.rollback)
        self.db.execute("SELECT 1")

    def test_upgrade_and_replace_accessories(self):
        from uuid import uuid4
        from psycopg.types.json import Jsonb
        from app.postgres_game_items import Loadout
        from app.postgres_game_inventory import catalog, equip, refresh
        from app.rule_errors import RuleError

        db = self.db
        with patch("app.db.MIGRATIONS", MIGRATIONS[:5]):
            apply_migrations(db)
        player = db.execute("INSERT INTO game.players(id,data) VALUES ('gear','{}') RETURNING *").fetchone()
        ids = []
        for slot, key in [( "back", "reed-cloak"), ("feet","trail-boots"), ("tool","survey-lens"),
                          (None,"survey-lens"), (None,"trail-boots")]:
            item = catalog()["craft"][key]
            ids.append(uuid4())
            db.execute("""INSERT INTO game.equipment_instances
                (id,owner_player_id,definition_id,definition_version,definition_snapshot,current_durability,
                 max_durability,created_at,origin_contract_id,equipped_slot)
                VALUES (%s,'gear',%s,1,%s,5,5,0,%s,%s)""",
                (str(ids[-1]), key, Jsonb(item), str(uuid4()), slot))
        refresh(db, player)
        db.execute("UPDATE game.players SET data=%s WHERE id='gear'", (Jsonb(player["data"]),))
        apply_migrations(db)
        self.assertEqual(apply_migrations(db), 0)
        migrated = db.execute("SELECT data FROM game.players WHERE id='gear'").fetchone()["data"]
        refresh(db, player)
        self.assertEqual(player["data"], migrated)

        def change(slot, index):
            command = Loadout(requestId=uuid4(), expectedVersion=1, slot=slot,
                instanceId=ids[index] if index is not None else None,
                expectedInstanceVersion=1 if index is not None else None)
            equip(db, player, command, 1)
            return player["data"]["equipmentLoadout"]["slots"]

        with self.assertRaises(RuleError):
            change("body", 3)
        slots = change("accessory_4", 3)
        self.assertEqual([slots[f"accessory_{n}"]["instanceId"] for n in range(1,5)], list(map(str,ids[:4])))
        with self.assertRaises(RuleError):
            change("accessory_1", 3)
        self.assertEqual(change("accessory_1", 4)["accessory_1"]["instanceId"], str(ids[4]))
        self.assertNotIn("accessory_4", change("accessory_4", None))

    def legacy(self):
        db = self.db
        with patch("app.db.MIGRATIONS", MIGRATIONS[:3]):
            apply_migrations(db)
        db.execute("""
            DELETE FROM game_meta.migrations;
            INSERT INTO game.players(id, data) VALUES ('demo', '{"version":7,"coins":42}');
            INSERT INTO game.player_save_slots VALUES
                ('demo','auto',gen_random_uuid(),1,'{"schemaVersion":1,"character":{"characterId":"demo","coins":42}}');
            ALTER TABLE game.player_save_slots RENAME TO character_save_slots;
            ALTER TABLE game.guild_recruitments RENAME COLUMN owner_player_id TO owner_character_id;
            INSERT INTO game.guild_recruitments VALUES ('demo','city',0);
            INSERT INTO game.channels VALUES ('channel','{"reservations":{"r":{"deadline":100}}}');
        """)

    def test_legacy(self):
        self.legacy()
        db = self.db
        self.assertEqual(apply_migrations(db), len(MIGRATIONS))
        self.assertEqual(apply_migrations(db), 0)
        self.assertEqual(db.execute("SELECT payload FROM game.player_save_slots").fetchone()["payload"],
                         {"schemaVersion": 2, "player": {"playerId": "demo", "coins": 42}})
        self.assertEqual(db.execute("SELECT data FROM game.players").fetchone()["data"], {"version": 7, "coins": 42})
        self.assertEqual(db.execute("SELECT owner_player_id FROM game.guild_recruitments").fetchone()["owner_player_id"], "demo")
        self.assertEqual(db.execute("SELECT due_at FROM game.reservation_deadlines").fetchone()["due_at"], 100)

    def test_conflict_rolls_back(self):
        self.legacy()
        db = self.db
        db.execute("""UPDATE game.players SET data='{"characterId":"demo","playerId":"other"}'""")
        with self.assertRaises(psycopg.errors.RaiseException):
            apply_migrations(db)
        db.execute("SELECT owner_character_id FROM game.guild_recruitments")
        db.execute("SELECT * FROM game.character_save_slots")
        self.assertFalse(db.execute("SELECT * FROM game_meta.migrations").fetchall())

    def test_upgrade_existing_identity(self):
        from app.identity_accounts import account_identity_exists
        from app.postgres_accounts import create_account
        db = self.db
        with patch("app.db.MIGRATIONS", MIGRATIONS[:3]):
            apply_migrations(db)
        db.execute("""INSERT INTO game.cognito_players(issuer,subject,player_id)
                      VALUES ('external',gen_random_uuid(),'existing')""")
        self.assertEqual(apply_migrations(db), len(MIGRATIONS)-3)
        self.assertTrue(account_identity_exists(db, "existing"))
        self.assertNotEqual(create_account(db, "existing", "sample-password"), "existing")
        with self.assertRaises(psycopg.errors.UniqueViolation):
            create_account(db, "existing", "another-password")
        self.assertEqual(db.execute("SELECT count(*) AS n FROM game.cognito_players").fetchone()["n"], 2)
        self.assertIsNone(db.execute("SELECT * FROM game.players").fetchone())

    def test_hash_mismatch(self):
        apply_migrations(self.db)
        self.db.execute("UPDATE game_meta.migrations SET digest='changed'")
        with self.assertRaises(RuntimeError):
            apply_migrations(self.db)

    def test_worker(self):
        with self.assertRaises(ValueError), worker_channel_transaction(self.db):
            self.fail()
        with connect() as session:
            session.autocommit = True
            with worker_channel_transaction(session) as db:
                db.execute("CREATE TEMP TABLE sample (id int PRIMARY KEY)")
                db.execute("INSERT INTO sample VALUES (1)")
            with self.assertRaises(psycopg.errors.UniqueViolation), worker_channel_transaction(session) as db:
                db.execute("INSERT INTO sample VALUES (2), (1)")
            self.assertEqual(session.execute("SELECT * FROM sample").fetchall(), [{"id": 1}])


class ParallelMigrationTests(TestCase):
    def test_parallel_initialization(self):
        with connect() as admin:
            admin.autocommit = True
            admin.execute("CREATE DATABASE parallel_init")
        with patch.dict(os.environ, DB_NAME="parallel_init"):
            self.check_parallel_initialization()

    def check_parallel_initialization(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: migrate(), range(2)))
        self.assertEqual(sorted(results), [0, len(MIGRATIONS)])
        with connect() as db:
            tables = db.execute("SELECT tablename FROM pg_tables WHERE schemaname='game'").fetchall()
            expected = """
                account_costumes account_rewards battle_preparation_deadlines battles borrowed_formation_operations
                channel_directory channel_jobs channels chat_tickets city_price_additions city_tax_settlements city_tax_snapshots
                cognito_players cognito_sessions commands consumable_craft_contracts direct_message_blocks
                direct_message_requests direct_messages equipment_craft_contracts equipment_history
                equipment_instances equipment_loadout_operations equipment_repair_contracts event_acknowledgements
                event_retention events guild_material_sales guild_recruitments guild_support_rewards hunt_ledger
                material_craft_contracts parcel_claim_lines parcel_claims party_loan_releases party_reward_settlements
                player_loans player_restore_requests player_save_slots players realtime_connections
                realtime_deliveries refining_contracts reservation_deadlines rewards season_archives story_characters
                story_reward_allocations story_reward_budgets story_reward_issuance_approvals story_reward_issuances
                story_reward_payments substitute_hunt_receipts system_parcels tickets worker_release_status worker_status
                world_choice_outages world_equipment_reviews world_equipment_snapshots world_equipment_transfers
                world_equipment_use world_inheritance_choices world_season_awards world_season_evidence
                world_season_starts world_seasons world_shop_orders world_tool_use
            """.split()
            self.assertCountEqual([row["tablename"] for row in tables], expected)


class AuthTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from app.postgres_auth_api import create_auth_api
        from app.postgres_accounts import create_account, grant_auth_role
        with connect() as admin:
            admin.autocommit = True
            admin.execute("CREATE DATABASE auth_test")
        env = patch.dict(os.environ, DB_NAME="auth_test")
        env.start()
        cls.addClassCleanup(env.stop)
        migrate()
        cls.password = "example-only-password"
        with connect() as db:
            cls.owner = create_account(db, "visitor", cls.password)
            db.execute("CREATE ROLE auth_api")
            grant_auth_role(db, "auth_api")
        cls.client = TestClient(create_auth_api())
        cls.addClassCleanup(cls.client.close)

    def login(self):
        response = self.client.post("/v1/auth/community/login",
                                    json={"login_name": "visitor", "password": self.password})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()["access_token"]

    def session(self, token):
        return self.client.post("/v1/auth/session", headers={"Authorization": "Bearer " + token})

    def test_http(self):
        for name in ("visitor", "absent"):
            result = self.client.post("/v1/auth/community/login", json={"login_name": name, "password": "wrong"})
            self.assertEqual(result.status_code, 401)
        invalid = self.client.post("/v1/auth/community/login", json={"password": self.password, "extra": True})
        self.assertNotIn(self.password, invalid.text)
        self.assertEqual(invalid.status_code, 422)
        first = self.login()
        session = self.session(first).json()
        self.assertEqual(session["user_id"], self.owner)
        second = self.login()
        self.assertEqual(self.session(first).status_code, 401)
        self.assertGreater(self.session(second).json()["generation"], session["generation"])
        self.assertEqual(self.client.post("/v1/auth/logout",
                         headers={"Authorization": "Bearer " + second}).status_code, 204)
        self.assertEqual(self.session(second).status_code, 401)

    def test_expiry_and_disable(self):
        token = self.login()
        with connect() as db:
            db.execute("UPDATE game_auth.accounts SET enabled=false")
        try:
            self.assertEqual(self.session(token).status_code, 401)
        finally:
            with connect() as db:
                db.execute("UPDATE game_auth.accounts SET enabled=true")
        self.assertEqual(self.session(token).status_code, 401)
        token = self.login()
        with connect() as db:
            db.execute("UPDATE game_auth.sessions SET expires_at=now()")
        self.assertEqual(self.session(token).status_code, 401)

    def test_permissions(self):
        from app.postgres_accounts import authenticate, issue_session, logout
        with connect() as db:
            db.execute("SET LOCAL ROLE auth_api")
            token = issue_session(db, "visitor", self.password)["access_token"]
            self.assertEqual(authenticate(db, token)["user_id"], self.owner)
            logout(db, token)
            for query in ("UPDATE game_auth.accounts SET enabled=false", "DELETE FROM game.players",
                          "SELECT * FROM game.cognito_sessions"):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege), db.transaction():
                    db.execute(query)

    def test_selected_player_and_external_generation(self):
        from types import SimpleNamespace
        from uuid import uuid4
        from app.cognito_game_sessions import read_cognito_game_session
        from app.postgres_accounts import require_player
        from app.rule_errors import RuleError
        token = self.login()
        with connect() as db:
            db.execute("""INSERT INTO game.players(id,data,active,generation)
                          VALUES ('story','{"version":1}',true,7)""")
            db.execute("INSERT INTO game.story_characters VALUES (%s,'demo','story',true)", (self.owner,))
            self.assertEqual(require_player(db, token, "story")["user_id"], self.owner)
            for other in (self.owner, "another"):
                with self.assertRaises(RuleError) as error:
                    require_player(db, token, other)
                self.assertEqual(error.exception.status, 403)
            row = db.execute("SELECT issuer,subject FROM game.cognito_players WHERE player_id=%s",
                             (self.owner,)).fetchone()
            identity = SimpleNamespace(**row, token_family=uuid4())
            db.execute("INSERT INTO game.cognito_sessions VALUES (%s,%s,7,'story')",
                       (self.owner, identity.token_family))
            self.assertEqual(read_cognito_game_session(identity, db), ("story", 7))
            db.execute("UPDATE game.players SET generation=8 WHERE id='story'")
            with self.assertRaises(RuleError):
                read_cognito_game_session(identity, db)
            db.rollback()

class PublicationDatabaseTests(TestCase):
    def test_only_catalog_revision_is_accepted(self):
        import hashlib
        import json
        from app.content_release import verify_source

        with connect() as admin:
            admin.autocommit = True
            admin.execute("CREATE DATABASE publication_test")
        with patch.dict(os.environ, DB_NAME="publication_test"):
            body = b"current"
            digest = hashlib.sha256(body).hexdigest()
            catalog = json.dumps({"sample.yaml": ["config.demo", digest]}, separators=(",", ":"))
            with connect() as db:
                db.execute("""CREATE SCHEMA content;
                    CREATE TABLE content.development_catalogs(ledger_name text, source_hash text, entries jsonb);
                    CREATE TABLE content.development_documents(ledger_name text, path text, source_hash text, body bytea)""")
                db.execute("INSERT INTO content.development_catalogs VALUES ('ledger',%s,%s)",
                           (hashlib.sha256(catalog.encode()).hexdigest(), catalog))
                for value in (b"previous", body):
                    db.execute("INSERT INTO content.development_documents VALUES ('ledger','sample.yaml',%s,%s)",
                               (hashlib.sha256(value).hexdigest(), value))
            files = {"ledger/sample.yaml": body, "deploy/game-ledger.json": b'{"ledger/sample.yaml":"config.demo"}'}
            with connect() as db:
                self.assertEqual(verify_source(db, files), 1)
                self.assertEqual(db.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"], "on")
            files["ledger/sample.yaml"] = b"previous"
            with connect() as db, self.assertRaisesRegex(ValueError, "불일치"):
                verify_source(db, files)
