from unittest import TestCase

from app.domain.season_goals import statement


class SeasonGoalsTests(TestCase):
    def test_account_deduplicates_sources_even_across_characters(self):
        rows = [dict(goal=goal, source_id=str(i), player_id=player)
                for player in ("deleted", "new")
                for goal, count in (("cities", 3), ("surveys", 2), ("victories", 10))
                for i in range(count)]
        self.assertEqual(statement(rows)["total"], 50)
        rows.append(dict(goal="surveys", source_id="other"))
        rows.extend(dict(goal="guild", source_id=player) for player in ("deleted", "new"))
        self.assertEqual(statement(rows)["total"], 100)

    def test_unknown_goal_cannot_silently_reduce_settlement(self):
        with self.assertRaises(ValueError):
            statement([dict(goal="unknown", source_id="1")])

    def test_only_accepted_combat_actions_mark_a_world_actor_once(self):
        from app.application.battle_turn import remember_world_actor

        data = dict(openWorldOnly=True, playMode="WORLD_STORY")
        battle = {}
        for kind in ("READY", "AUTO_PLAY", "END_TURN", "SURRENDER"):
            remember_world_actor(data, battle, "idle", kind)
        remember_world_actor({}, battle, "story", "ATTACK")
        self.assertEqual(battle, {})
        for kind in ("GUARD", "ATTACK", "MOVE", "SKILL"):
            remember_world_actor(data, battle, kind, kind)
            remember_world_actor(data, battle, kind, kind)
        self.assertEqual(battle["worldBattleActors"], ["GUARD", "ATTACK", "MOVE", "SKILL"])

    def test_evidence_is_scoped_to_character_and_approval_time(self):
        from app.application.season_points import valid_evidence

        source = dict(starts_at=100, ends_at=200)
        original = dict(goal="surveys", source_id="lake", player_id="hero", confirmed_at=100)

        def accepted(**changes):
            return valid_evidence(original | changes, {"hero": {}}, source, 210)

        self.assertTrue(accepted())
        self.assertTrue(accepted(confirmed_at=199.99))
        self.assertFalse(accepted(player_id="other"))
        self.assertFalse(accepted(source_id=" "))
        self.assertFalse(accepted(goal="guild", source_id="other"))
        self.assertTrue(accepted(goal="guild", source_id="hero"))
        for timestamp in (99, 200, 210, float("inf"), float("nan")):
            self.assertFalse(accepted(confirmed_at=timestamp))
        for timestamp in (200, 210):
            self.assertTrue(accepted(goal="victories", confirmed_at=timestamp))
        for timestamp in (99, 211, float("inf"), float("nan")):
            self.assertFalse(accepted(goal="victories", confirmed_at=timestamp))

    def test_award_failure_isolated_and_commit_required(self):
        from unittest.mock import MagicMock, patch
        from psycopg import IntegrityError, OperationalError
        from psycopg.errors import LockNotAvailable
        from app.application import season_points

        db = MagicMock()
        keys = [dict(world_id="one", season_id="first", owner_id=str(i)) for i in range(5)]
        with patch.object(season_points, "pending", return_value=keys), patch.object(
                season_points, "database_time", return_value=210), patch.object(season_points, "award") as award:
            award.side_effect = [ValueError(), LockNotAvailable(), None, dict(total=0), dict(total=50)]
            db.transaction.return_value.__exit__.side_effect = [False, False, False, IntegrityError(), False]
            with self.assertLogs(level="ERROR") as events:
                self.assertEqual(season_points.tick(db), 1)
            self.assertEqual(len(events.output), 2)
            self.assertEqual(award.call_args.args[1], keys[-1])
            db.transaction.return_value.__exit__.side_effect = None
            db.transaction.return_value.__exit__.return_value = False
            award.side_effect = OperationalError()
            with self.assertRaises(OperationalError):
                season_points.tick(db)
