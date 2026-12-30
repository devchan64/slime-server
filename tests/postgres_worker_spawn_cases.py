"""일회용 PostgreSQL에서 실제 채널 임대와 배치 교체의 저장 경계를 검사한다."""

import os
from unittest import TestCase
from unittest.mock import patch

from psycopg import sql
from psycopg.types.json import Jsonb

from app.application.worker_jobs import tick_active_fields
from app.db import connect, migrate
from app.domain import game_states as states
from app.domain.field_encounter import INSTANCE_ID, MONSTERS
from app.domain.spawn_count import ENEMY_COUNT
from app.postgres_game_coop import FORMAT
from app.postgres_game_world import RESERVATIONS, SPAWN_VERSION, refresh_spawn_version

DATABASE = "worker_spawn_test"
GROUP = "sample"
DRAW = "app.domain.spawn_count.randint"
FUTURE = 4102444800
CURRENT = 5
SAVED = 4
PARTY = "party"
RESERVATION = "reservation"
BATTLE = "battle"


def sample_field(name):
    positions = [dict(column=2, row=2), dict(column=3, row=2)]
    group = dict(id=GROUP, kind=GROUP, movement={}, disposition="PASSIVE",
                 placement=dict(type=states.PLACEMENT_FIXED, positions=positions))
    encounter = dict(sizeClass="small", enemyCount=2, minEnemyCount=1, maxEnemyCount=2)
    return dict(name=name, spawnVersion=CURRENT, spawn_groups=[group], sizes={},
                spawn_encounters={GROUP: encounter}, spawn_cells={(2, 2), (3, 2)},
                terrain=dict(columns=5, rows=5), spawn=dict(startPoint=dict(column=0, row=0), safeRadius=0))


class WorkerSpawnTests(TestCase):
    @classmethod
    def setUpClass(cls):
        with connect() as admin:
            admin.autocommit = True
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DATABASE)))
        env = patch.dict(os.environ, DB_NAME=DATABASE)
        env.start()
        cls.addClassCleanup(env.stop)
        migrate()

    def setUp(self):
        self.name = self.id()
        self.field = sample_field(self.name)
        self.world = dict(mapDefinitionId=self.name, version=0, status=states.CHANNEL_OPEN,
                          monsters=[], reservations={})
        with patch(DRAW, side_effect=[1, 2]):
            refresh_spawn_version(self.world, dict(self.field, spawnVersion=SAVED), 0)
        with connect() as db:
            db.execute("INSERT INTO game.channels VALUES (%s,%s)", (self.name, Jsonb(self.world)))
            db.execute("""INSERT INTO game.channel_directory(channel_id,map_definition_id,address)
                          VALUES (%s,%s,'a'||(SELECT count(*)+1 FROM game.channel_directory))""",
                       (self.name, self.name))

    def save_fixture(self):
        with connect() as db:
            db.execute("UPDATE game.channels SET data=%s WHERE id=%s", (Jsonb(self.world), self.name))

    def scan(self):
        """각 검사 주기는 새 연결에서 실행하고 별도 연결로 커밋된 결과를 읽는다."""
        with connect() as worker:
            worker.autocommit = True
            tick_active_fields(worker, {self.name: self.field})
        with connect() as reader:
            return reader.execute("SELECT data FROM game.channels WHERE id=%s", (self.name,)).fetchone()["data"]

    def assert_replaced_once(self):
        with patch(DRAW, side_effect=[2, 1]) as draw:
            updated = self.scan()
            self.assertEqual(updated[SPAWN_VERSION], CURRENT)
            self.assertEqual([m[ENEMY_COUNT] for m in updated[MONSTERS]], [2, 1])
            old_ids = {m[INSTANCE_ID] for m in self.world[MONSTERS]}
            self.assertTrue(old_ids.isdisjoint(m[INSTANCE_ID] for m in updated[MONSTERS]))
            self.assertFalse(updated[RESERVATIONS])
            self.assertEqual(self.scan(), updated)
            self.assertEqual(draw.call_count, 2)

    def test_world_habitat_traces_survive_new_worker_connection(self):
        self.world.update(worldSeasonId="first", worldSeasonEndsAt=FUTURE, spawnVersion=CURRENT)
        self.field.update(cells={(x, y) for x in range(5) for y in range(5)}, edges=set(),
                          slots={m["id"]: dict(encounter=dict(speciesId="field-rabbit"))
                                 for m in self.world[MONSTERS]})
        self.save_fixture()
        with connect() as db:
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)",
                       (self.name, self.name, Jsonb(dict(mode=states.PLAYER_FIELD))))
        saved = self.scan()
        for monster in saved[MONSTERS]:
            trace, = monster["worldTracks"]["traces"]
            self.assertEqual((trace["sequence"], trace["groupMinimum"]), (1, 2))
            self.assertEqual(trace["expiresAt"] - trace["createdAt"], 180)
        self.assertEqual(self.scan(), saved)

    def test_same_version_preserves_instances_and_individual_counts(self):
        self.world[SPAWN_VERSION] = CURRENT
        self.save_fixture()
        with patch(DRAW) as draw:
            self.assertEqual(self.scan(), self.world)
            self.assertEqual(self.scan(), self.world)
            draw.assert_not_called()

    def test_battle_end_waits_for_respawn_deadline(self):
        monster = self.world[MONSTERS][0]
        with connect() as db:
            db.execute("INSERT INTO game.battles VALUES (%s,%s,%s)",
                       (BATTLE, self.name, Jsonb(dict(status=states.BATTLE_ACTIVE))))
        # 전투 행만으로도 교체를 보류해야 한다.
        self.assertEqual(self.scan(), self.world)
        monster.update(state=states.MONSTER_ENGAGED, battleId=BATTLE)
        self.save_fixture()
        self.assertEqual(self.scan(), self.world)
        with connect() as db:
            db.execute("UPDATE game.battles SET data=%s WHERE id=%s",
                       (Jsonb(dict(status=states.BATTLE_FINISHED)), BATTLE))
        monster.update(state=states.MONSTER_COOLDOWN, battleId=None, until=FUTURE)
        self.save_fixture()
        self.assertEqual(self.scan(), self.world)
        monster.update(until=0)
        self.save_fixture()
        self.assert_replaced_once()

    def reserve_first_monster(self):
        monster = self.world[MONSTERS][0]
        monster.update(state=states.MONSTER_RESERVED)
        reservation = dict(id=RESERVATION, monsterId=monster["id"], instance=monster[INSTANCE_ID],
                           members=[self.name], partyId=PARTY, deadline=FUTURE)
        self.world[RESERVATIONS][RESERVATION] = reservation
        self.save_fixture()
        with connect() as db:
            player = dict(mode=states.PLAYER_RESERVED, version=0, partyId=PARTY)
            db.execute("INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)",
                       (self.name, self.name, Jsonb(player)))
        return reservation

    def test_reservation_expiry_triggers_refresh_in_same_scan(self):
        reservation = self.reserve_first_monster()
        self.assertEqual(self.scan(), self.world)
        reservation.update(deadline=0)
        self.save_fixture()
        self.assert_replaced_once()

    def test_expired_reservation_still_waits_for_battle_preparation(self):
        reservation = self.reserve_first_monster()
        monster = self.world[MONSTERS][0]
        with connect() as db:
            battle = dict(status=states.BATTLE_PREPARING, format=FORMAT, preparationDeadline=FUTURE)
            db.execute("INSERT INTO game.battles VALUES (%s,%s,%s)", (self.name, self.name, Jsonb(battle)))
        reservation.update(deadline=0)
        self.save_fixture()
        released = self.scan()
        self.assertFalse(released[RESERVATIONS])
        self.assertEqual(released[SPAWN_VERSION], SAVED)
        self.assertEqual(released[MONSTERS][0][INSTANCE_ID], monster[INSTANCE_ID])
        with connect() as db:
            db.execute("UPDATE game.battles SET data=%s WHERE id=%s",
                       (Jsonb(dict(status=states.BATTLE_FINISHED)), self.name))
        self.assert_replaced_once()
