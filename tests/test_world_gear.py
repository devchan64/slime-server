from uuid import uuid4
from unittest import TestCase

from app.domain import world_drops, world_gear


def adventurer(*definitions):
    return dict(openWorldOnly=True, playMode="WORLD_STORY", skills={"monster_dissection": 3},
                equipmentLoadout=dict(slots={
                    f"accessory_{index}": dict(definitionId=key, currentDurability=1)
                    for index, key in enumerate(definitions, 1)
                }))


class FieldEquipment(TestCase):
    def test_knife_changes_preservation_only_at_freeze(self):
        hero = adventurer("dissection-knife")
        battle = dict(id="battle", monsterInstanceId="spawn")
        target = dict(id="enemy", appearance="wolf", hp=0)
        world_drops.freeze(battle, dict(skillId="monster_dissection"), [("hero", "hero", hero)])
        hero["equipmentLoadout"]["slots"].clear()
        world_drops.record_finish(battle, dict(id="hero"), target, 1, "ATTACK", 10, None)
        self.assertEqual(world_drops.condition(battle, target), "intact")
        self.assertEqual(battle["dissectionLevel"], 3)
        battle["dissectionSnapshot"].pop("knifeBonus")
        self.assertEqual(world_drops.condition(battle, target), "normal")

    def test_tool_is_world_only_and_must_be_intact(self):
        hero = adventurer("dissection-knife")
        self.assertFalse(world_gear.equipped(dict(hero, openWorldOnly=False), "dissection-knife"))
        hero["equipmentLoadout"]["slots"]["accessory_1"]["currentDurability"] = 0
        self.assertFalse(world_gear.equipped(hero, "dissection-knife"))

    def test_city_recipe_options_and_price(self):
        from app import postgres_game_production as production
        from app.rule_errors import RuleError

        for key in world_gear.PRODUCTS:
            kind = "craft" if key in production.recipes("craft") else "consumable"
            spec = production.recipes(kind)[key]
            with self.subTest(key=key):
                menu = production.options(adventurer(), kind, key, spec)
                self.assertEqual(len(menu.get("materialSlots", [menu.get("materialSelection")])), len(spec["recipe"]))
                quote, _ = production.quote(None, dict(id="hero", data=adventurer()), "iseulon-workshop", kind, key, 1)
                self.assertEqual(quote["productionResult"]["productId"], key)
                self.assertGreater(quote["costP"], 0)
                with self.assertRaises(RuleError):
                    production.quote(None, dict(id="hero", data={}), "iseulon-workshop", kind, key, 1)

    def test_pudding_and_incense_from_production_batches(self):
        from app.postgres_game_inventory import consume
        from app.postgres_game_production import quote
        from app.rule_errors import RuleError
        from app.domain.field_encounter import aggressive_monster

        hero = dict(adventurer(), attributes=dict(body=2), hp=2, position=dict(column=0, row=0), productionBatches=[])
        for key in ("slime-pudding", "monster-incense"):
            order, _ = quote(None, dict(id="hero", data=hero), "iseulon-workshop", "consumable", key, 1)
            hero["productionBatches"].append(dict(batchId=key, quantity=1, productionResult=order["productionResult"]))
        consume(hero, "production-batch:slime-pudding", "outside", 0, "eat")
        self.assertEqual(hero["hp"], 5)
        with self.assertRaises(RuleError):
            consume(hero, "production-batch:monster-incense", "town", 1, "town", field=dict(town=True))
        consume(hero, "production-batch:monster-incense", "outside", 2, "light", field=dict(town=False))
        self.assertFalse(hero["productionBatches"])
        self.assertTrue(world_gear.incense_active(hero, "outside", 181))
        self.assertFalse(world_gear.incense_active(hero, "other", 181))
        self.assertFalse(world_gear.incense_active(hero, "outside", 182))
        enemy = dict(id="m", position=dict(column=3, row=0), state="AVAILABLE", disposition="AGGRESSIVE", monsterInstanceId="m")
        args = hero, dict(m=dict(group={})), dict(monsters=[enemy])
        self.assertIsNone(aggressive_monster(*args))
        self.assertIs(aggressive_monster(*args, radius_bonus=1), enemy)

    def test_boots_do_not_change_shared_table(self):
        data = adventurer("reed-boots", "reed-boots")
        cost = dict(baseCost=1, extraCost=2, extraChanceBasisPoints=4000)
        fields = dict(home=dict(costs={"mud":cost,"reed-bed":cost,"road":cost}))
        adjusted = world_gear.route_fields(data, fields, "costs")["home"]["costs"]
        view = world_gear.movement_view(data, dict(movementCosts=dict(rows=[dict(tileId=k,fp=cost) for k in adjusted])))
        self.assertEqual([row["fp"] for row in view["movementCosts"]["rows"]], list(adjusted.values()))
        self.assertEqual([rule["extraCost"] for rule in adjusted.values()], [1,1,2])
        self.assertEqual(cost["extraCost"], 2)

    def test_tarp_and_scope_preview(self):
        from app.application.player_view import field_rest_preview
        from app.player_rest import _rested_copy
        from app.postgres_game_observation import scouting_options

        data = dict(adventurer("camp-tarp", "starlight-scope"), hp=3, attributes=dict(body=2), lastMapId="home",
                    fieldRestStartedAt=0, position=dict(column=3,row=0))
        field = dict(spawn=dict(startPoint=dict(column=0,row=0),safeRadius=1))
        fields = dict(home=field)
        self.assertEqual(field_rest_preview(data, fields, current_map_id="home")["recoveryPerMinute"], 3)
        self.assertEqual(_rested_copy(data, data, fields, 1)["hp"], 6)
        self.assertEqual(world_gear.camp_bonus(data, dict(town=True)), 0)
        skill = dict(scouting=3)
        self.assertEqual(scouting_options(skill, data)["range"], scouting_options(skill)["range"] + 1)
        self.assertEqual(scouting_options({}, data)["range"], 0)

    def test_boots_charge_matches_preview_and_keeps_random_threshold(self):
        from unittest.mock import patch
        from app import field_movement
        from app.domain.field_points import initialize

        field = dict(terrain={}, tiles={}, codes={}, costVersion=1,
                     costs=dict(mud=dict(baseCost=1, extraCost=2, extraChanceBasisPoints=4000)))
        for roll, cost in ((3999, 2), (4000, 1)):
            hero = dict(adventurer("reed-boots"), position=dict(column=0,row=0))
            initialize(hero, 100)
            hero["fp"] = 10
            with patch.object(field_movement, "field_tile_at", return_value="mud"), patch.object(
                field_movement.secrets, "randbelow", return_value=roll
            ):
                field_movement.charge(field, "marsh", hero, dict(column=1,row=0), 100, "move")
            self.assertEqual(hero["fp"], 10-cost)
            self.assertEqual(hero["lastMovementCost"]["cost"], cost)

    def test_scope_allows_one_more_tile_and_charges_normal_scout_cost(self):
        from unittest.mock import patch
        from app import postgres_game_observation as observation
        from app.rule_errors import RuleError

        hero = dict(adventurer("starlight-scope"), skills=dict(scouting=3, literacy=3),
                    fp=15, position=dict(column=0, row=0))
        preview = observation.scouting_options(hero["skills"], hero)
        enemy = dict(id="m", state="AVAILABLE", monsterInstanceId=str(uuid4()),
                     position=dict(column=preview["range"]+1, row=0))
        args = None, dict(data=hero), dict(monsters=[enemy]), {}, dict(name="home", slots=dict(m={})), "m", 10
        with patch.object(observation, "randbelow", return_value=99):
            with self.assertRaises(RuleError):
                observation.scout(*args)
            self.assertEqual(hero["fp"], 15)
            enemy["position"]["column"] -= 1
            observation.scout(*args)
            self.assertEqual(hero["fp"], 15-preview["fpCost"])
