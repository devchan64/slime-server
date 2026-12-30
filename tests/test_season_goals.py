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
