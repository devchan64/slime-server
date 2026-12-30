from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from app.application import guild
from app.domain import game_states
from app.loan_formation import selected_loans
from app.postgres_game_guild import Candidate
from app.rule_errors import RuleError


class WorldLoans(TestCase):
    def setUp(self):
        self.db = Mock()
        self.scope = dict(worldId="main", worldSeasonId="first")
        self.world = dict(self.scope, openWorldOnly=True, playMode=game_states.WORLD_STORY)
        self.player = dict(id="borrower", data=self.world)

    @patch.object(guild, "account_owner", side_effect=lambda db, pid: pid)
    def test_direct_contract_checks_locked_candidate(self, owner):
        source = str(uuid4())
        command = Candidate(requestId=uuid4(), expectedVersion=1, playerId=source)
        result = self.db.execute.return_value.fetchone
        result.return_value = dict(data=self.world)
        self.assertEqual(guild.lock_candidate(self.db, self.player, command.playerId), result.return_value)
        for data in ({}, dict(self.world, worldId="other"), dict(self.world, worldSeasonId="second"),
                     dict(self.world, storyRegionReview={})):
            with self.subTest(data=data), self.assertRaises(RuleError):
                result.return_value = dict(data=data)
                guild.lock_candidate(self.db, self.player, source)

    def test_legacy_contract_is_story_only(self):
        self.db.execute.return_value.fetchall.return_value = [
            dict(id="story", snapshot={}), dict(id="world", snapshot=dict(loanScope=self.scope))
        ]
        for data, expected in (({}, ["story"]), (self.world, ["world"]),
                               (dict(self.world, worldSeasonId="second"), [])):
            data["borrowedPartyLoanIds"] = ["story", "world"]
            self.assertEqual([r["id"] for r in selected_loans(self.db, dict(id="user", data=data))], expected)
