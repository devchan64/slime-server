from contextlib import nullcontext
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, call, patch

from app.application import field_tick, worker_jobs
from app import channel_jobs


class WorkerSpawnRefreshTests(TestCase):
    def test_first_scan_and_retry_skip_current_newer_and_city(self):
        session = Mock()
        session.transaction.return_value = nullcontext()
        field = dict(spawnVersion=5)
        fields = dict(old=field, live=field, newer=field, city=dict(name="city"))
        rows = [dict(channel_id=name, map_definition_id=name, spawn_version=version, needs_tick=name == "live")
                for name, version in (("old", None), ("live", 5), ("newer", 6), ("city", 1))]
        session.execute.return_value.fetchall.return_value = rows
        with patch.object(worker_jobs, "expire_party"), patch.object(worker_jobs, "tick_field") as tick:
            for version in (None, 2, 5):
                rows[0]["spawn_version"] = version
                worker_jobs.tick_active_fields(session, fields)
        retry = call(session, "old", field, refresh_only=True)
        active = call(session, "live", field)
        self.assertEqual(tick.call_args_list, [retry, active, retry, active, active])

    def test_battle_reservation_and_cooldown_defer_without_partial_replacement(self):
        db = Mock()
        field = dict(name="empty", spawnVersion=5, spawn_groups=[], spawn_encounters={},
                     spawn_cells=set(), terrain={}, spawn={})
        world = dict(spawnVersion=2, monsters=[], reservations=[])
        for battle, reservations, monsters in [
            ({"status": "ACTIVE"}, [], []), ({"status": "PREPARING"}, [], []),
            (None, ["reserved"], []), (None, [], [dict(state="ENGAGED")]),
            (None, [], [dict(state="COOLDOWN", until=11)]),
        ]:
            db.execute.return_value.fetchone.return_value = battle
            world.update(reservations=reservations, monsters=monsters)
            before = deepcopy(world)
            self.assertFalse(field_tick.refresh_channel_spawn(db, "empty", world, field, 10))
            self.assertEqual(world, before)
        self.assertTrue(field_tick.refresh_channel_spawn(db, "empty", world, field, 11))
        self.assertEqual(world["spawnVersion"], 5)
        self.assertFalse(field_tick.refresh_channel_spawn(db, "empty", world, field, 12))

    def test_refresh_only_rechecks_locked_version_and_skips_gameplay(self):
        db = Mock()
        world = dict(status="OPEN", version=8, spawnVersion=5)
        db.execute.return_value.fetchone.return_value = dict(data=world)
        job = channel_jobs.Job("map", "worker", 1, 8)
        with (patch.object(field_tick, "worker_channel_transaction", return_value=nullcontext(db)),
              patch.object(channel_jobs, "claim", return_value=job),
              patch.object(channel_jobs, "validate"), patch.object(channel_jobs, "database_time", return_value=1),
              patch.object(channel_jobs, "complete") as complete,
              patch.object(field_tick, "recover_defeated") as recover,
              patch.object(field_tick, "respawn") as respawn, patch.object(field_tick.world_tracks, "advance") as advance):
            self.assertFalse(field_tick.tick_field(db, "map", dict(name="map", spawnVersion=5), refresh_only=True))
            complete.assert_called_once_with(db, job)
            for action in (recover, respawn, advance):
                action.assert_not_called()
            self.assertEqual(db.execute.call_count, 1)
