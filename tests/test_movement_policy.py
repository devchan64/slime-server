"""한 배포본의 통행 조건이 월드, 야외 이동과 전투에 같이 적용되는지 확인한다."""

from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch

import yaml

from app.field_movement import can_step, charge
from app.postgres_game_movement import approach, move, preview, surface
from app.rule_errors import RuleError
from app.postgres_game_maps import link_maps
from app.postgres_game_world import field_cells, field_visuals
from app.terrain_costs import TERRAIN_COST_LEDGER, release_costs


class MovementPolicyTests(TestCase):
    def setUp(self):
        self.source = yaml.safe_load(Path(TERRAIN_COST_LEDGER).read_bytes())
        self.rows = {row["tileId"]: row for row in self.source["data"]["rows"]}

    def load(self):
        return release_costs({TERRAIN_COST_LEDGER: yaml.safe_dump(self.source).encode()})

    def test_public_edges_and_ramps_match_field_movement(self):
        start, middle, end = [dict(column=x, row=0) for x in range(3)]
        terrain = dict(columns=3, rows=1, terrainMovementVersion=1, elevations=[[0, 1, 1]],
                       ramps=[dict(start=start, end=middle)])
        field = dict(terrain=terrain, tiles=["ggg"], codes=dict(g="grass"), spawn={}, connections=[],
                     cells={(0, 0), (1, 0), (2, 0)}, edges={frozenset(((2, 0), (1, 0)))})
        link_maps(dict(sample=field), {}, {})
        view = field["view"] | field_visuals(terrain, {}, {})
        self.assertTrue(can_step(field, start, middle))
        self.assertEqual(view["ramps"], [dict(start=start, end=middle)])
        self.assertFalse(can_step(field, middle, end))
        self.assertFalse(can_step(field, end, middle))
        self.assertEqual(view["blockedEdges"], [dict(start=middle, end=end)])
        field["edges"].clear()
        link_maps(dict(sample=field), {}, {})
        self.assertEqual(field["view"]["blockedEdges"], [])
        self.assertTrue(can_step(field, end, middle))

    def test_long_approach_skips_unpayable_tiles_but_keeps_initial_surplus(self):
        road = dict(baseCost=1, extraCost=0, extraChanceBasisPoints=0)
        board = dict(columns=5, rows=1, elevations=[[0]*5], blocked=[], tiles=["aabaa"],
                     apCosts=dict(a=road, b=dict(road, baseCost=4)))
        actor = dict(id="hero", side="ally", position=dict(column=0, row=0), ap=3, maxAp=3)
        target = dict(id="enemy", hp=1, position=dict(column=4, row=0))
        battle = dict(battlefield=board, units=[actor, target], movementRandom=dict(seed="sample", counter=0))
        for maximum, balance, policy, rate, possible in [
            (3, 3, 2, 5000, False), (5, 3, 1, 6000, False), (5, 5, 1, 6000, True),
            (5, 1, 2, 2000, True), (5, 1, 2, 1999, False),
        ]:
            actor.update(maxAp=maximum, ap=balance)
            battle.update(apRecoveryPolicyVersion=policy, recoveryBasisPoints=rate)
            before = deepcopy(battle)
            plan = approach(battle, actor, [target], [(1, 1)])
            self.assertEqual(plan is not None, possible)
            self.assertEqual(battle, before)

    def test_battle_preview_approach_and_charge_share_base_ap(self):
        self.rows["grass"]["ap"].update(baseCost=3, extraChanceBasisPoints=0)
        board = dict(surface(dict(terrain=["ggg"]), table=self.load()), columns=3, rows=1)
        hero = dict(id="hero", side="ally", position=dict(column=0, row=0), ap=2)
        target = dict(id="enemy", hp=1, position=dict(column=2, row=0))
        battle = dict(battlefield=board, units=[hero, target], turnId=1,
                      movementRandom=dict(seed="sample", counter=0))
        dest = dict(column=1, row=0)
        before = deepcopy(battle)
        self.assertEqual(preview(battle, hero), [])
        self.assertIsNone(approach(battle, hero, [target], [(1, 1)]))
        with self.assertRaises(RuleError):
            move(battle, hero, dest)
        self.assertEqual(battle, before)

        hero.update(ap=3)
        self.assertEqual(approach(battle, hero, [target], [(1, 1)])[2], dest)
        self.assertEqual(preview(battle, hero)[0]["minimumApCost"], 3)
        move(battle, hero, dest)
        self.assertEqual((hero["ap"], hero["position"]), (0, dest))
        self.assertEqual(battle["lastMovement"]["movementCharges"][0]["cost"], 3)

    def test_one_release_controls_field_and_battle_without_changing_prior_snapshot(self):
        prior = self.load()
        rule = dict(baseCost=1, extraCost=0, extraChanceBasisPoints=0)
        self.rows["boulder"].update(walkable=True, fp=dict(rule, baseCost=2), ap=rule)
        table = self.load()
        terrain = dict(columns=2, rows=1, blocked=[], ramps=[])
        codes = dict(g="grass", b="boulder")
        tiles = dict(rows=["gb"])
        start, end = dict(column=0, row=0), dict(column=1, row=0)
        player = dict(position=start, fp=5, fpUpdatedAt=0, fpLoginDate=None)
        field = dict(terrain=terrain, tiles=tiles["rows"], codes=codes, edges=set(),
                     costs=table.fp, costVersion=table.version)
        for policy, allowed in [(prior, False), (table, True)]:
            field["cells"] = field_cells(terrain, tiles, {}, codes, {}, blocked_tiles=policy.blocked_tiles)
            self.assertEqual(can_step(field, start, end), allowed)
            with patch("app.postgres_game_movement.costs", side_effect=AssertionError):
                board = surface(dict(terrain=["gb"]), table=policy)
            self.assertEqual(not board["blocked"], allowed)
        field["edges"] = {frozenset({(0, 0), (1, 0)})}
        before = deepcopy(player)
        with patch("app.field_movement.secrets.randbelow") as roll:
            self.assertFalse(can_step(field, start, end))
            self.assertEqual(player, before)
            field["edges"].clear()
            charge(field, "example", player, end, 0, "request")
            roll.assert_not_called()
        self.assertEqual(player["fp"], 3)
        self.assertEqual(player["lastMovementCost"]["cost"], 2)

    def test_invalid_flags_costs_and_missing_tiles_fail_before_use(self):
        row = self.rows["boulder"]
        for change in [dict(walkable=0), dict(walkable=True), dict(ap=self.rows["grass"]["ap"])]:
            with patch.dict(row, change), self.assertRaises(ValueError):
                self.load()
        rows = self.source["data"]["rows"]
        rows.append(row)
        with self.assertRaises(ValueError):
            self.load()
        rows.pop()
        rows.remove(row)
        with self.assertRaises(ValueError):
            self.load()

    def test_denial_and_replay_do_not_spend_or_roll(self):
        from app.application import field_move
        from app.rule_errors import RuleError

        start, end = dict(column=0, row=0), dict(column=1, row=0)
        data = dict(version=1, mode="FIELD", position=start, fp=5, fpUpdatedAt=0, fpLoginDate=None)
        player = dict(id=1, active=False, data=data, channel="example", head=1)
        body = MagicMock(requestId="request", expectedVersion=1)
        body.model_dump_json.return_value = "{}"
        body.position.model_dump.return_value = end
        field = dict(terrain=dict(columns=2, rows=1, ramps=[]), tiles=["gg"], codes=dict(g="grass"),
                     edges=set(), cells={(0, 0)}, costs=self.load().fp, costVersion=4)
        db = self.enterContext(patch.object(field_move, "connect")).return_value.__enter__.return_value
        db.execute.return_value.fetchone.return_value = dict(name="example", data={})
        for name in ("aggro", "save_progress", "record_command", "append_state"):
            self.enterContext(patch.object(field_move, name))
        self.enterContext(patch.object(field_move, "lock_roster", return_value=({}, player, None)))
        self.enterContext(patch.object(field_move.channel_jobs, "database_time", return_value=1))
        state = dict(channelStatus="OPEN", channel=dict(id="example", mapDefinitionId="example"))
        self.enterContext(patch.object(field_move, "snapshot", return_value=state))
        previous = self.enterContext(patch.object(field_move, "previous_command", return_value=None))
        roll = self.enterContext(patch("app.field_movement.secrets.randbelow", return_value=9999))
        field["costs"]["grass"]["extraChanceBasisPoints"] = 500
        args = body, {"example": field}, "token"
        before = deepcopy(player)
        with self.assertRaises(RuleError) as error:
            field_move.move_player(*args)
        self.assertEqual(error.exception.code, field_move.rule_codes.UNREACHABLE)
        self.assertEqual(player, before)
        roll.assert_not_called()
        field["cells"].add((1, 0))
        result = field_move.move_player(*args)
        previous.return_value = dict(result=result)
        self.assertEqual(field_move.move_player(*args), result)
        self.assertEqual((data["position"], data["fp"], data["version"]), (end, 4, 2))
        roll.assert_called_once()
        field_move.record_command.assert_called_once()
