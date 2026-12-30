from unittest import TestCase
from unittest.mock import Mock

from app.application.characters import require_deletion_settled
from app.domain.world_season import DURATION
from app.rule_errors import RuleError


class WorldDeletionTests(TestCase):
    def setUp(self):
        self.db = Mock()
        self.db.execute.return_value.fetchone.return_value = None
        self.data = dict(worldId="sample", worldSeasonId="second",
                         worldSeasonStartsAt=313200, worldSeasonPolicyVersion=1)
        self.end = 313200 + DURATION

    def test_close_requires_snapshot_from_exact_boundary(self):
        require_deletion_settled(self.db, "hero", self.data, self.end-1)
        self.db.execute.assert_not_called()
        with self.assertRaises(RuleError) as blocked:
            require_deletion_settled(self.db, "hero", self.data, self.end)
        self.assertEqual(blocked.exception.code, "WORLD_SETTLEMENT_PENDING")
        self.assertEqual(self.db.execute.call_args.args[1], ("sample", "second", "hero"))
        self.db.execute.return_value.fetchone.return_value = {"ok": True}
        require_deletion_settled(self.db, "hero", self.data, self.end)

    def test_unclaimed_choice_checks_both_seasons_after_close(self):
        self.data["worldInheritance"] = dict(sourceSeasonId="first")
        self.db.execute.return_value.fetchone.return_value = {"ok": True}
        require_deletion_settled(self.db, "hero", self.data, self.end)
        self.assertCountEqual([call.args[1] for call in self.db.execute.call_args_list],
                              [("sample", "first", "hero"), ("sample", "second", "hero")])

    def test_invalid_season_or_unfinished_battle_cannot_bypass_review(self):
        for changes in (dict(worldSeasonStartsAt=1), dict(mode="RESERVED"), dict(mode="IN_BATTLE")):
            with self.subTest(changes=changes), self.assertRaises(RuleError):
                require_deletion_settled(self.db, "hero", dict(self.data, **changes), self.end)
