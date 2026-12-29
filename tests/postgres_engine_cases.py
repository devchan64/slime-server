"""엔진 교체 전부터 사용한 서버 판정과 저장 상태의 호환 예시."""
from unittest import TestCase

from app.battle_damage import roll_attack_damage
from app.postgres_game_movement import can_step, draw, footprint, routes
from app.field_movement import can_step as field_step


def cell(x, y):
    return dict(column=x, row=y)


class EngineCompatibility(TestCase):
    def test_arena_preserves_each_side_and_candidate_order(self):
        from contextlib import nullcontext
        from unittest.mock import patch
        from app import postgres_game_combat as combat

        raw = dict(columns=4, rows=2, allySpawns=[[1, 0], [0, 0]], enemySpawns=[[2, 1], [3, 1]])
        with (
            patch.object(combat, "open_verified_map_read_snapshot", return_value=nullcontext((None, "sample"))),
            patch.object(combat, "read_verified_map_source_document", return_value=dict(data=raw)),
            patch.object(combat, "surface", return_value={}),
        ):
            board = combat.arena(dict(lock="sample"), "shore")
        self.assertEqual(board["allySpawns"], [cell(1, 0), cell(0, 0)])
        self.assertEqual(board["enemySpawns"], [cell(2, 1), cell(3, 1)])

    def test_explicit_arena_rejects_invalid_spawn_and_ground_before_surface_and_retries(self):
        from unittest.mock import patch
        from app import postgres_game_combat as combat
        from app.rule_errors import RuleError

        raw = dict(columns=4, rows=3, terrain=["bggg", "gggg", "gggg"], obstacleLayout="explicit",
                   allySpawns=[[1, 0], [0, 0], [0, 1], [1, 1]], enemySpawns=[[2, 2], [3, 2], [3, 1], [2, 1]])
        with (
            patch.object(combat, "open_verified_map_read_snapshot") as snapshot,
            patch.object(combat, "read_verified_map_source_document", return_value=dict(data=raw)) as read,
            patch.object(combat, "surface", return_value={}) as surface,
        ):
            snapshot.return_value.__enter__.return_value = (None, "sample")
            with self.assertRaisesRegex(RuleError, "차단 칸") as failure:
                combat.arena(dict(lock="sample"), "shore", fixed=True)
            self.assertEqual(failure.exception.code, combat.WORLD_UNAVAILABLE)
            read.assert_called_once()
            surface.assert_not_called()
            raw["terrain"][0] = "gggg"
            tile = dict(position=cell(0, 0), textureKey="grass")
            raw["groundOverrides"] = [tile, tile]
            with self.assertRaisesRegex(RuleError, "지면 외형 좌표") as failure:
                combat.arena(dict(lock="sample"), "shore")
            self.assertEqual(failure.exception.code, combat.WORLD_UNAVAILABLE)
            surface.assert_not_called()
            raw["groundOverrides"] = [tile]
            board = combat.arena(dict(lock="sample"), "shore")
            self.assertEqual(board["groundOverrides"], [tile])
            self.assertEqual(board["allySpawns"], [cell(1, 0), cell(0, 0), cell(0, 1), cell(1, 1)])

    def test_arena_requires_one_obstacle_per_blocked_cell_before_rendering(self):
        from unittest.mock import patch
        from app import postgres_game_combat as combat
        from app.rule_errors import RuleError

        raw = dict(columns=4, rows=3, terrain=["ggbg", "gggg", "gggg"], obstacleLayout="explicit",
                   allySpawns=[[1, 0], [0, 0], [0, 1], [1, 1]], enemySpawns=[[2, 2], [3, 2], [3, 1], [2, 1]])
        rock = dict(position=cell(2, 0), role="obstacle", blockedCells=[[2, 0]], kind="decoration", textureKey="rock")
        with (
            patch.object(combat, "open_verified_map_read_snapshot") as snapshot,
            patch.object(combat, "read_verified_map_source_document", return_value=dict(data=raw)) as read,
            patch.object(combat, "surface", return_value={}) as surface,
        ):
            snapshot.return_value.__enter__.return_value = (None, "sample")
            for objects in ([], [rock, rock], [dict(rock, position=None)]):
                raw["objects"] = objects
                with self.subTest(objects=objects):
                    with self.assertRaises(RuleError) as failure:
                        combat.arena(dict(lock="sample"), "shore")
                    self.assertEqual(failure.exception.code, combat.WORLD_UNAVAILABLE)
            surface.assert_not_called()
            raw["objects"] = [rock]
            read.side_effect = [dict(data=raw), dict(data={"rock": {"anchorY": 0.9}})]
            board = combat.arena(dict(lock="sample", name="coast"), "shore")
            surface.assert_called_once_with(raw)
            read.assert_called_with("sprite-display-properties.yaml")
            self.assertEqual(board["objects"][0]["anchorY"], 0.9)
            self.assertEqual(board["objects"][0]["blockedCells"], [[2, 0]])
            self.assertEqual(board["sourceMapId"], "coast")
            self.assertNotIn("selection", board)

    def test_arena_rejects_bad_heights_and_can_retry_on_flat_ground(self):
        from unittest.mock import patch
        from app import postgres_game_combat as combat
        from app.rule_errors import RuleError

        raw = dict(columns=4, rows=3, terrain=["gggg"] * 3, obstacleLayout="explicit",
                   allySpawns=[[1, 0], [0, 0], [0, 1], [1, 1]], enemySpawns=[[2, 2], [3, 2], [3, 1], [2, 1]])
        with (
            patch.object(combat, "open_verified_map_read_snapshot") as snapshot,
            patch.object(combat, "read_verified_map_source_document", return_value=dict(data=raw)),
        ):
            snapshot.return_value.__enter__.return_value = (None, "sample")
            for heights in (["0000"], ["0000", "0000", [0, 0, 0, False]], ["000x"] * 3):
                with self.subTest(heights=heights):
                    raw["elevations"] = heights
                    with self.assertRaises(RuleError) as failure:
                        combat.arena(dict(lock="sample"), "shore")
                    self.assertEqual(failure.exception.code, combat.WORLD_UNAVAILABLE)
            del raw["elevations"]
            board = combat.arena(dict(lock="sample"), "shore")
            self.assertEqual(board["elevations"], [[0] * 4] * 3)
            self.assertNotIn("elevations", raw)

    def test_field_load_rejects_invalid_bridge_before_opening_deck(self):
        from app.domain.field_terrain import field_terrain_for_movement

        bridge = dict(id="crossing", start=cell(0, 0), end=cell(2, 0), elevation=2)
        source = dict(columns=3, rows=1, terrainMovementVersion=2, elevations=["202"], bridges=[bridge])
        for change, message in (
            (dict(elevations=["222"]), "상판"),
            (dict(elevations=["002"]), "진입점"),
            (dict(bridges=[bridge, bridge]), "중복"),
            (dict(bridges=[bridge, dict(bridge, id="second")]), "겹칩니다"),
            (dict(bridges=[dict(bridge, end=cell(3, 0))]), "범위"),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, message):
                field_terrain_for_movement(dict(source, **change))
        self.assertEqual(field_terrain_for_movement(source)["elevations"], [[2, 0, 2]])
        self.assertEqual(source["elevations"], ["202"])

    def test_only_height_movement_fields_require_strict_source_rows(self):
        from app.domain.field_terrain import field_terrain_for_movement

        source = dict(columns=2, rows=1, terrainMovementVersion=2)
        for change in ({}, dict(elevations=[[0, 21]]), dict(elevations=[["1", 2]]),
                       dict(elevations=["01"], ramps=[{}])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                field_terrain_for_movement(dict(source, **change))
        source["elevations"] = ["09"]
        self.assertEqual(field_terrain_for_movement(source)["elevations"], [[0, 9]])
        self.assertEqual(source["elevations"], ["09"])
        legacy = dict(columns=2, rows=1, terrainMovementVersion=1, ramps=[{}])
        self.assertEqual(field_terrain_for_movement(legacy), legacy)
        legacy["elevations"] = [["1", 2]]
        self.assertEqual(field_terrain_for_movement(legacy)["elevations"], [[1, 2]])

    def test_town_rejects_unregistered_tiles_before_building_the_walkable_set(self):
        from app.postgres_game_maps import town_map

        layout = dict(columns=5, rows=1, buildings=[], connections=[], startPoint=cell(0, 0))
        for terrain in (["gwhqx"], ["gwhq"], ["gwhqb", "gwhqb"]):
            with self.subTest(terrain=terrain), self.assertRaisesRegex(ValueError, "도시 지형"):
                town_map("sample", dict(layout, terrainRows=terrain), {}, {})
        source = dict(layout, terrainRows=["gwhqb"])
        town = town_map("sample", source, {}, {})
        self.assertEqual(town["cells"], {(0, 0)})
        town["codes"].clear()
        self.assertEqual(town_map("sample", source, {}, {})["codes"]["g"], "grass")

    def test_town_keeps_legacy_null_flat_and_rejects_fractional_height(self):
        from app.postgres_game_maps import town_map

        layout = dict(columns=2, rows=1, terrainRows=["gg"], buildings=[], connections=[], startPoint=cell(0, 0))
        for source in (layout, dict(layout, elevations=None)):
            self.assertEqual(town_map("sample", source, {}, {})["terrain"]["elevations"], [[0, 0]])
        with self.assertRaisesRegex(ValueError, "sample 도시 높이"):
            town_map("sample", dict(layout, elevations=[[0, 1.5]]), {}, {})

    def test_field_visuals_apply_manual_anchors_only_to_registered_scenery(self):
        from app.postgres_game_world import field_visuals

        tree = dict(kind="billboard", textureKey="tree", billboardBlocksMovement=True)
        tower = dict(kind="ward-tower")
        unknown = dict(kind="decoration", textureKey="missing")
        shared = dict(billboardAnchorMode="tile-intersection", anchorY=0.5)
        properties = {"tree": shared, "ward-tower-v1": shared}
        result = field_visuals({}, dict(objects=[tree, tower, unknown]), properties)
        self.assertEqual(result["objects"], [
            tree | shared | dict(billboardPlacementAnchor="bottom"), tower | shared, unknown,
        ])
        self.assertNotIn("billboardPlacementAnchor", tree)
        self.assertNotIn("billboardBlocksMovement", shared)

    def test_random_streams_and_old_battles(self):
        state = dict(seed="sample", counter=0)
        battle = dict(damageRandom=state.copy())
        self.assertEqual([roll_attack_damage(battle, 8) for _ in range(5)], [2, 5, 4, 3, 5])
        self.assertEqual([draw(state) for _ in range(5)], [2675, 9529, 3998, 8925, 3344])
        self.assertEqual(battle["damageRandom"]["counter"], 5)
        self.assertEqual(state["counter"], 5)
        self.assertEqual(roll_attack_damage({}, 8), 8)

    def test_terrain_defaults_and_size_fallback(self):
        board = dict(columns=3, rows=2, elevations=[[0, 1, 2], [0, 0, 0]])
        field = dict(terrain=board, cells={(1, 0)}, edges=set())
        self.assertTrue(can_step(board, cell(0, 0), cell(1, 0)))
        self.assertFalse(field_step(field, cell(0, 0), cell(1, 0)))
        self.assertEqual(footprint(dict(appearance="giant"), cell(2, 1), board),
                         {(1, 0), (1, 1), (2, 0), (2, 1)})
        with self.assertRaises(KeyError):
            footprint(dict(sizeClass="unknown"), cell(1, 1), board)

    def test_release_costs_do_not_leak_between_battles_and_field_view(self):
        from app.content_release import collect
        from app.postgres_game_movement import surface
        from app.terrain_costs import field_cost_view, release_costs

        table = release_costs(collect())
        view = field_cost_view(table)
        self.assertTrue(all(set(row) == {"tileId", "fp"} for row in view["rows"]))
        grass = next(row for row in view["rows"] if row["tileId"] == "grass")
        grass["fp"]["baseCost"] = 99
        self.assertEqual(table.fp["grass"]["baseCost"], 1)
        first = surface(dict(terrain=["g"]))
        first["apCosts"]["grass"]["baseCost"] = 99
        self.assertEqual(surface(dict(terrain=["g"]))["apCosts"]["grass"]["baseCost"], 1)

    def test_spear_approach_needs_positive_ap_even_after_extra_cost(self):
        from unittest.mock import patch
        from app import postgres_game_combat as combat

        from app.postgres_game_tactics import equip_guild_novice

        actor = dict(id="loan:1", owner="loan:1", sourceKind="GUILD", side="ally", position=cell(0, 0))
        equip_guild_novice(actor)
        target = dict(position=cell(3, 0))
        with (patch.object(combat.escort_ai, "choose", return_value=None),
              patch.object(combat, "skill_choice", return_value=None)):
            for ap, expected in ((-1, "END_TURN"), (0, "END_TURN"), (1, "APPROACH")):
                with self.subTest(ap=ap):
                    self.assertEqual(combat.automatic_action({}, dict(actor, ap=ap), target), expected)

    def test_recovery_consumes_penalty_once_and_preserves_legacy_default(self):
        from app.postgres_game_tactics import recover_ap

        unit = dict(ap=-2, maxAp=5, nextTurnApRecoveryPenalty=1)
        battle = dict(apRecoveryPolicyVersion=2)
        recover_ap(unit, battle)
        self.assertEqual(unit, dict(ap=-1, maxAp=5))
        recover_ap(unit, battle)
        self.assertEqual(unit["ap"], 1)
        recover_ap(unit, dict(apRecoveryPolicyVersion=99))
        self.assertEqual(unit["ap"], 5)

    def test_expected_and_conservative_cost_without_draw(self):
        board = dict(columns=2, rows=2, blocked=[], elevations=[[0, 0], [0, 0]],
                     tiles=["ab", "aa"], apCosts={
                         "a": dict(baseCost=1, extraChanceBasisPoints=0, extraCost=0),
                         "b": dict(baseCost=1, extraChanceBasisPoints=5000, extraCost=3)})
        hero = dict(id="hero", position=cell(0, 0))
        battle = dict(units=[hero], battlefield=board, movementRandom=dict(counter=0))
        for conservative, direct in [(False, 25000), (True, 40000)]:
            paths = list(routes(battle, hero, conservative=conservative))
            self.assertIn((20000, cell(1, 1), ((0, 1), (1, 1))), paths)
            self.assertIn((direct, cell(1, 0), ((1, 0),)), paths)
        self.assertEqual(battle["movementRandom"]["counter"], 0)

    def test_field_and_saved_battle_ramps_keep_different_contracts(self):
        start, end = cell(0, 0), cell(1, 0)
        ramp = dict(start=end, end=dict(start, extra=True))
        board = dict(columns=2, rows=1, elevations=[[0, 2]], ramps=[ramp], terrainMovementVersion=1)
        field = dict(terrain=board, cells={(1, 0)}, edges=set())
        self.assertTrue(field_step(field, start, end))
        self.assertFalse(can_step(board, start, end))
        ramp["end"] = start
        board["terrainMovementVersion"] = 99
        self.assertFalse(field_step(field, start, end))
        self.assertTrue(can_step(board, start, end))

    def test_height_mode_ignores_ramp_and_unknown_field_rejects_flat_ground(self):
        start, end = cell(0, 0), cell(1, 0)
        board = dict(columns=2, rows=1, elevations=[[2, 0]], terrainMovementVersion=2,
                     ramps=[dict(start=start, end=end)])
        field = dict(terrain=board, cells={(1, 0)}, edges=set())
        self.assertFalse(field_step(field, start, end))
        self.assertFalse(can_step(board, start, end))
        board["elevations"] = [[0, 0]]
        board["terrainMovementVersion"] = 99
        self.assertFalse(field_step(field, start, end))
        self.assertTrue(can_step(board, start, end))

    def test_unknown_field_version_does_not_mask_truncated_height_grid(self):
        terrain = dict(columns=2, rows=1, elevations=[[0]], terrainMovementVersion=99)
        field = dict(terrain=terrain, cells={(1, 0)}, edges=set())
        with self.assertRaises(IndexError):
            field_step(field, cell(0, 0), cell(1, 0))

    def test_bridge_deck_height_is_resolved_once(self):
        start, middle, end = cell(0, 0), cell(1, 0), cell(2, 0)
        bridge = dict(start=start, end=end, elevation=2)
        terrain = dict(columns=3, rows=1, elevations=[[2, 0, 2]], bridges=[bridge])
        field = dict(terrain=terrain, cells={(1, 0)}, edges=set())
        self.assertTrue(field_step(field, start, middle))
        battle = dict(terrain, elevations=[[2, 2, 2]], bridges=[[start, middle, end]])
        self.assertTrue(can_step(battle, start, middle))

    def test_oversized_formation_fails_without_mutation_and_can_retry(self):
        from app.postgres_game_movement import fit_spawns
        from app.rule_errors import RuleError

        board = dict(columns=1, rows=2, blocked=[], enemySpawns=[cell(0, 1)])
        giant = dict(side="enemy", appearance="giant", position=cell(-1, 0))
        battle = dict(battlefield=board, units=[giant], movementRandom={})
        with self.assertRaises(RuleError) as failure:
            fit_spawns(battle)
        self.assertEqual(failure.exception.code, "PARTY_FORMATION_INVALID")
        self.assertEqual(giant["position"], cell(-1, 0))
        board["columns"] = 2
        fit_spawns(battle)
        self.assertEqual(giant["position"], cell(0, 1))

    def test_failed_formation_preserves_every_position(self):
        from app.postgres_game_movement import fit_spawns
        from app.rule_errors import RuleError

        board = dict(columns=2, rows=1, blocked=[cell(0, 0)], allySpawns=[cell(1, 0)])
        units = [dict(side="ally", position=cell(0, 0)) for _ in range(2)]
        battle = dict(battlefield=board, units=units, movementRandom={})
        with self.assertRaises(RuleError) as failure:
            fit_spawns(battle)
        self.assertEqual(failure.exception.code, "PARTY_FORMATION_INVALID")
        self.assertEqual([unit["position"] for unit in units], [cell(0, 0), cell(0, 0)])

    def test_preview_and_move_share_costs_but_only_move_advances_counter(self):
        from app.postgres_game_movement import move, preview

        board = dict(columns=3, rows=1, blocked=[], elevations=[[0, 0, 0]], tiles=["aab"], apCosts={
            "a": dict(baseCost=1, extraCost=2, extraChanceBasisPoints=0),
            "b": dict(baseCost=1, extraCost=2, extraChanceBasisPoints=10000),
        })
        hero = dict(id="hero", position=cell(0, 0), ap=4)
        state = dict(seed="sample", counter=0)
        battle = dict(battlefield=board, units=[hero], movementRandom=state, turnId=1)
        destination = cell(2, 0)
        option = next(item for item in preview(battle, hero) if item["position"] == destination)
        self.assertEqual(option, dict(position=destination, minimumApCost=4, maximumApCost=4, expectedApCost=4.0))
        self.assertEqual((state["counter"], hero["ap"]), (0, 4))

        move(battle, hero, destination)
        self.assertEqual((state["counter"], hero["ap"], hero["position"]), (1, 0, destination))
        charges = battle["lastMovement"]["movementCharges"]
        self.assertEqual([(item["cost"], item["balanceAfter"]) for item in charges], [(1, 3), (3, 0)])

    def test_routes_and_push_share_only_living_blockers(self):
        from app.postgres_game_tactics import push_destination

        board = dict(columns=5, rows=1, elevations=[[0] * 5], blocked=[])
        actor = dict(id="attacker", hp=1, position=cell(0, 0))
        target = dict(id="target", hp=1, position=cell(1, 0))
        fallen = dict(id="fallen", hp=0, position=cell(2, 0))
        blocker = dict(id="blocker", hp=1, position=cell(3, 0))
        battle = dict(battlefield=board, units=[actor, target, fallen, blocker])
        self.assertEqual(push_destination(battle, actor, target, target), cell(2, 0))
        self.assertEqual([pos for _, pos, _ in routes(battle, target)], [cell(1, 0), cell(2, 0)])
        self.assertEqual(target["position"], cell(1, 0))

    def test_public_battle_shares_one_search_only_for_current_viewer(self):
        from copy import deepcopy
        from unittest.mock import patch
        from app.domain.game_states import BATTLE_ACTIVE
        from app.postgres_game_combat import public_battle
        from slime_engine.routes import weighted_routes

        board = dict(columns=2, rows=1, blocked=[], elevations=[[0, 0]], tiles=["aa"],
                     apCosts={"a": dict(baseCost=1, extraCost=1, extraChanceBasisPoints=5000)})
        hero = dict(id="hero", hp=1, ap=3, position=cell(0, 0), side="ally", range=[1, 1])
        battle = dict(id="battle", status=BATTLE_ACTIVE, monsterId="m", version=1, turnId=1,
                      battlefield=board, units=[hero], participants=["hero"], movementRandom=dict(counter=0))
        original = deepcopy(battle)
        with patch("slime_engine.battle_routes.weighted_routes", wraps=weighted_routes) as search:
            observer = public_battle(battle, "observer")
            self.assertNotIn("movementOptions", observer)
            self.assertEqual(observer["tactics"]["moves"], [])
            search.assert_not_called()
            own = public_battle(battle, "hero")
            search.assert_called_once()
            move = own["tactics"]["moves"][0]
            self.assertEqual(move["path"], [cell(1, 0)])
            self.assertEqual(move["expectedApCost"], 1.5)
            self.assertNotIn("path", own["movementOptions"][0])
            self.assertEqual(battle, original)


class BattleBridgeTests(TestCase):
    def setUp(self):
        from unittest.mock import patch

        costs = patch("app.postgres_game_movement.costs", return_value=(1, dict(grass=1, water=None, road=2)))
        costs.start()
        self.addCleanup(costs.stop)

    def test_surface_and_client_keep_row_order_and_spawn_lists(self):
        from app.postgres_game_battle_view import client_field
        from app.postgres_game_movement import surface

        board = surface(dict(terrain=["gw", "wg"], elevations=["00", "00"]))
        board.update(allySpawns=[cell(0, 0)], enemySpawns=[cell(1, 1)])
        view = client_field(board)
        self.assertEqual(view["blocked"], [cell(1, 0), cell(0, 1)])
        self.assertEqual(view["cells"], [
            dict(column=0, row=0, terrain="grass"), dict(column=1, row=0, terrain="water"),
            dict(column=0, row=1, terrain="water"), dict(column=1, row=1, terrain="grass"),
        ])
        self.assertEqual(view["allySpawns"], [cell(0, 0)])
        self.assertEqual(view["enemySpawns"], [cell(1, 1)])

    def test_battle_rejects_negative_origin_and_outside_bridge(self):
        from app.postgres_game_movement import surface

        board = dict(columns=2, rows=1, elevations=[[0, 0]])
        self.assertFalse(can_step(board, cell(-1, 0), cell(0, 0)))
        bridge = dict(start=cell(-2, 0), end=cell(0, 0), elevation=1)
        with self.assertRaisesRegex(ValueError, "범위"):
            surface(dict(terrain=["gg"], bridges=[bridge]))

    def test_short_legacy_bridge_preserves_both_endpoints(self):
        from app.postgres_game_movement import surface

        bridge = dict(start=cell(0, 0), end=cell(1, 0))
        board = surface(dict(terrain=["gg"], elevations=["12"], bridges=[bridge]))
        self.assertEqual(board["bridges"], [[cell(0, 0), cell(1, 0)]])
        self.assertEqual(board["tiles"], [["grass", "grass"]])
        self.assertEqual(board["elevations"], [[1, 2]])

    def test_reversed_bridge_replaces_only_deck_and_unblocks_it(self):
        from app.postgres_game_movement import surface

        bridge = dict(start=cell(2, 0), end=cell(0, 0), elevation=2)
        board = surface(dict(terrain=["gwg"], elevations=["103"], bridges=[bridge]))
        self.assertEqual(board["bridges"], [[cell(2, 0), cell(1, 0), cell(0, 0)]])
        self.assertEqual(board["tiles"], [["grass", "road", "grass"]])
        self.assertEqual(board["elevations"], [[1, 2, 3]])
        self.assertEqual(board["blocked"], [])

    def test_zero_length_and_diagonal_are_rejected(self):
        from app.postgres_game_movement import surface

        for end in (cell(0, 0), cell(1, 1)):
            bridge = dict(start=cell(0, 0), end=end)
            with self.subTest(end=end), self.assertRaisesRegex(ValueError, "시작점과 끝점"):
                surface(dict(terrain=["gg", "gg"], elevations=["11", "11"], bridges=[bridge]))


class FieldGridCompatibility(TestCase):
    def test_battlefield_uses_movement_ids_instead_of_palette_names(self):
        from app.postgres_game_movement import surface

        board = surface(dict(terrain=["rtyeR"], elevations=["00000"]))
        self.assertEqual(board["tiles"], [["boulder", "wall", "wall", "reed-bed", "dry-soil-branches"]])
        self.assertEqual(board["blocked"], [cell(0, 0), cell(1, 0), cell(2, 0)])

    def test_bridge_opens_interior_before_objects_and_view_keeps_row_order(self):
        from app.postgres_game_maps import link_maps
        from app.postgres_game_world import field_cells

        terrain = dict(columns=4, rows=2, blocked=[[1, 0], [0, 1], [4, 0]],
                       bridges=[dict(start=cell(0, 0), end=cell(3, 0))])
        tiles = dict(rows=["wwww", "...."], objects=[
            dict(kind="ward-tower", position=cell(2, 0)),
            dict(kind="tree", textureKey="oak", position=cell(3, 1), billboardBlocksMovement=False),
        ])
        properties = dict(oak=dict(billboardBlocksMovement=True, groundFootprintColumns=2,
                                   groundFootprintRows=1, position=cell(1, 1)))
        codes = {"w": "water", ".": "grass"}
        cells = field_cells(terrain, tiles, {}, codes, properties)
        self.assertEqual(cells, {(1, 0), (1, 1), (2, 1)})
        field = dict(terrain=terrain, cells=cells, connections=[], tiles=tiles["rows"], codes=codes, spawn={})
        link_maps(dict(sample=field), {}, {})
        self.assertEqual(field["view"]["blocked"],
                         [cell(0, 0), cell(2, 0), cell(3, 0), cell(0, 1), cell(3, 1)])
