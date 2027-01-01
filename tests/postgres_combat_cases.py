from unittest import TestCase
from unittest.mock import Mock, patch
from types import SimpleNamespace

from app.postgres_game_combat import charge_turn, loot, turn
from app.postgres_game_encounter import respawn
from app.rule_errors import RuleError


class CombatTests(TestCase):
    def test_invalid_charge_record_keeps_balance_and_recovery_clock(self):
        points = dict(fp=8, fpUpdatedAt=0, fpLoginDate=None)
        leader = dict(id="leader", data=points.copy())
        for marker in (dict(fpPayerId="other"), dict(fpChargedTurnId=4)):
            battle = dict(status="ACTIVE", turnId=3, units=[dict(id="leader")],
                          participants=["leader"], **marker)
            with self.subTest(marker=marker), self.assertRaises(RuleError):
                charge_turn(battle, leader, 180)
            self.assertEqual(leader["data"], points)

    def test_auto_step_fallback_and_blocked_route(self):
        from app.postgres_game_combat import player_auto_step
        hero=dict(id="me",side="ally",hp=4,maxHp=10,ap=4,position=dict(column=0,row=0),range=[1,1])
        enemy=dict(id="e",side="enemy",hp=3,position=dict(column=2,row=0))
        board=dict(columns=3,rows=1,blocked=[],elevations=[[0]*3])
        battle=dict(units=[hero,enemy],turnId=1,battlefield=board)
        step=player_auto_step(battle)
        self.assertEqual(step,dict(type="MOVE",position=dict(column=1,row=0)))
        self.assertEqual(hero["position"]["column"],0)
        board["blocked"]=[step["position"]]
        self.assertEqual(player_auto_step(battle),dict(type="END_TURN"))
        board["blocked"]=[]
        hero.update(position=step["position"],ap=3)
        self.assertEqual(player_auto_step(battle),dict(type="ATTACK",targetId="e"))
        hero["ap"]=2
        self.assertEqual(player_auto_step(battle),dict(type="END_TURN"))

    def test_path_attack_and_fraction(self):
        hero = dict(id="me", side="ally", hp=3, position=dict(column=0,row=0), attack=4, defense=1, range=[1,1])
        enemy = dict(id="e", side="enemy", hp=2, position=dict(column=2,row=0), attack=2, defense=1, range=[1,1])
        battle = dict(units=[hero,enemy], turnId=1, battlefield=dict(columns=3,rows=1,blocked=[],elevations=[[0]*3]))
        player = dict(hp=2,hpFractionHundredths=30,healthPrecisionPolicyVersion=1)
        with self.assertRaises(RuleError):
            turn(battle,SimpleNamespace(turnId=1,type="ATTACK",targetId="e"),player)
        turn(battle,SimpleNamespace(turnId=1,type="END_TURN"),player)
        self.assertEqual(enemy["position"], dict(column=1,row=0))
        turn(battle,SimpleNamespace(turnId=2,type="GUARD"),player)
        self.assertEqual((player["hp"],player["hpFractionHundredths"]),(1,30))
        self.assertEqual(turn(battle,SimpleNamespace(turnId=3,type="ATTACK",targetId="e"),player),"WIN")

    def test_surrender_drops_only_defeated(self):
        battle = dict(id="b", units=[dict(id="a", side="enemy",hp=0),dict(id="b",side="enemy",hp=2)],
                      drops=dict(coins=4,materials=[dict(materialId="m",chanceBasisPoints=10000,minimum=2,maximum=2)]))
        with patch("app.postgres_game_combat.secrets.randbelow",side_effect=[1,0,0,9999]):
            result = loot(battle,"SURRENDER")
        self.assertEqual(result["materials"],[dict(materialId="m",quantity=1)])
        self.assertEqual(result["coins"],4)

    def test_random_respawn_avoids_occupied_and_safe_cells(self):
        origin = dict(column=1,row=0)
        m = dict(id="m",state="COOLDOWN",until=10,soloRespawn=True,position=origin,movement=dict(origin=origin))
        world = dict(monsters=[m,dict(position=dict(column=2,row=0))])
        group = dict(placement=dict(type="RANDOM",center=origin,radius=3),disposition="PASSIVE",movement={})
        field = dict(cells={(i,0) for i in range(4)},slots={"m":dict(group=group,encounter=dict(sizeClass="small",enemyCount=1))},
                     spawn=dict(startPoint=dict(column=0,row=0),safeRadius=0),terrain=dict(columns=4,rows=1))
        self.assertTrue(respawn(world,field,10))
        self.assertEqual(m["position"],dict(column=3,row=0))
        self.assertFalse(respawn(world,field,20))

    def test_aggro_prefers_nearest_and_skips_safe_zone(self):
        from app.postgres_game_encounter import aggro
        player = dict(data=dict(position=dict(column=1,row=0), mode="FIELD", attributes={"body":1}, hp=10))
        field = dict(slots={k:dict(group={"aggroRange":2}) for k in ("a","b")},
                     spawn=dict(startPoint=dict(column=0,row=0), safeRadius=1))
        monsters = [dict(id=k, monsterInstanceId=k, position=dict(column=x,row=0),
                         disposition="AGGRESSIVE",state="AVAILABLE") for k,x in [("a",4),("b",3)]]
        with patch("app.application.battle_turn.engage") as engage:
            aggro(None,player,field,dict(monsters=monsters),1)
            engage.assert_not_called()
            player["data"]["position"]["column"] = 2
            aggro(None,player,field,dict(monsters=monsters),1)
            self.assertEqual(engage.call_args.args[4]["id"],"b")

    def test_aggro_charges_account_after_terrain_debt(self):
        from app.application import account_field_points, battle_turn

        db = Mock()
        owner = dict(id="owner", data=dict(fp=-1, fpUpdatedAt=1, fpLoginDate=None))
        player = dict(id="child", channel="sample", data=dict(
            position=dict(column=2, row=0), mode="FIELD", attributes={"body": 1}, hp=10,
        ))
        account_field_points.bind_account(db, owner["id"], player, [owner, player])
        field = dict(slots={"b": dict(group={"aggroRange": 2})},
                     spawn=dict(startPoint=dict(column=0, row=0), safeRadius=1))
        monster = dict(id="b", monsterInstanceId="b", position=dict(column=3, row=0),
                       disposition="AGGRESSIVE", state="AVAILABLE")
        battle = dict(id="sample", status="ACTIVE", turnId=1,
                      units=[dict(id="child")], participants=["child"])
        with (patch.object(battle_turn, "start", return_value=battle),
              patch.object(battle_turn, "deploy"), patch.object(battle_turn, "save_world")):
            battle_turn.aggro(db, player, field, dict(monsters=[monster]), 1)
        self.assertEqual(owner["data"]["fp"], -2)
        self.assertEqual((battle["fpPayerId"], battle["fpChargedTurnId"]), ("child", 1))
        battle_turn.charge_leader_turn(db, player, battle, 1)
        self.assertEqual(owner["data"]["fp"], -2)
        self.assertNotIn("fp", player["data"])


class SpectatorProjectionTests(TestCase):
    def test_health_visibility(self):
        from app.postgres_game_spectating import public_view

        enemy = dict(side="enemy", position=dict(column=1,row=0), appearance="sample", hp=5, maxHp=10)
        battle = dict(id="sample", units=[enemy], turnId=1, battlefield={})

        def view(level):
            return public_view(battle, "visitor", dict(skills={"monster_lore":level}))["units"][0]

        for level in (0, -1, True, "1"):
            self.assertNotIn("healthBand", view(level))
        self.assertNotIn("sizeClass", view(0))
        enemy.update(sizeClass="large", monsterTypeId="beast")
        self.assertEqual(view(0)["sizeClass"], "large")
        self.assertEqual(view(0)["monsterTypeId"], "beast")
        self.assertEqual(view(1)["healthBand"], "LOW")
        enemy.update(healthPrecisionPolicyVersion=1, hpFractionHundredths=1)
        self.assertEqual(view(1)["healthBand"], "HIGH")
        enemy.update(hp=0, hpFractionHundredths=0)
        self.assertEqual(view(1)["healthBand"], "DEFEATED")
        self.assertFalse({"hp","maxHp","hpFractionHundredths"} & view(1).keys())
        enemy.pop("maxHp")
        self.assertNotIn("healthBand", view(1))
        enemy.update(maxHp=10, storyOpponent=True, name="여행자", nameTranslations={"ko":"여행자","en":"Traveler"})
        self.assertNotIn("healthBand", view(1))
        self.assertEqual(view(1)["appearance"], "beast")
        enemy.update(monsterTypeId="guard", sizeClass="medium")
        self.assertEqual(view(1)["appearance"], "human")
        self.assertEqual(view(1)["monsterTypeId"], "guard")
        self.assertNotIn("healthBand", view(1))
        self.assertEqual(view(1)["nameTranslations"]["en"], "Traveler")

    def test_result_projection(self):
        from app.postgres_game_spectating import public_result

        action = dict(action="ATTACK", turnId=1, actorIndex=0, internal=True,
                      presentation=dict(sequence=1, actorIndex=0, targetIndex=1, damage=20))
        result = public_result(dict(id="sample", result="WIN", finalActions=[action]*51, loot="private"))
        self.assertEqual(len(result["finalActions"]), 50)
        self.assertNotIn("loot", result)
        self.assertNotIn("internal", result["finalActions"][0])
        self.assertNotIn("damage", result["finalActions"][0]["presentation"])


class SupportTurns(TestCase):
    def test_support_pattern_and_victory(self):
        from app.postgres_game_combat import automatic_turn
        hero = dict(id="hero",side="ally",position=dict(column=0,row=0),hp=5,maxHp=10)
        helper = dict(id="loan:helper",side="ally",position=dict(column=1,row=0),hp=6,maxHp=10,
                      range=[1,1],attack=10,equipment=dict(slots={}),automaticPattern=dict(version=1,rules=[
                          dict(condition="SELF_HP",hpPercent=50,action="END_TURN"),
                          dict(condition="ALWAYS",action="SKILL"),
                          dict(condition="ALLY_HP",hpPercent=50,action="ATTACK"),
                          dict(condition="ALWAYS",action="APPROACH"),
                          dict(condition="ALWAYS",action="END_TURN")]))
        enemy = dict(id="e",side="enemy",hp=1,defense=1,position=dict(column=3,row=0))
        battle = dict(units=[hero,helper,enemy], turnId=1,
                      battlefield=dict(columns=4,rows=1,blocked=[],elevations=[[0]*4]))
        automatic_turn(battle,helper,[enemy])
        self.assertEqual(helper["position"]["column"],2)
        helper.update(hp=5)
        automatic_turn(battle,helper,[enemy])
        self.assertEqual(battle["spectatorActions"][-1]["action"],"END_TURN")
        helper.update(hp=6,hpOffset=99)
        self.assertEqual(turn(battle,SimpleNamespace(turnId=1,type="END_TURN"),{}),"WIN")
        self.assertEqual(battle["spectatorActions"][-1]["actorIndex"],1)


class LoanTacticsTests(TestCase):
    def setUp(self):
        from app.postgres_game_tactics import capture_tactics
        pos = lambda x: dict(column=x,row=0)
        self.hero = dict(id="leader",position=pos(0),hp=2,maxHp=10,side="ally",defense=1)
        self.enemy = dict(id="enemy",position=pos(2),hp=50,maxHp=50,defense=1,attack=5,range=[1,1],side="enemy")
        self.weapon = dict(instanceId="weapon",category="longsword",currentDurability=1,weightG=3000)
        self.armor = dict(instanceId="armor",category="armor",currentDurability=7,weightG=7000,defenseFlat=3)
        self.data = dict(attributes=dict(body=3,spirit=4),skills=dict(escort_tactics=7,healing_magic=1,
            longsword_technique=1,fire_magic=1),battleSkillLoadout=["longsword_technique","fire_magic","healing_magic","escort_tactics"])
        self.actor = dict(id="loan:a",position=pos(1),hp=20,maxHp=20,attack=18,defense=6,side="ally",
            equipment=dict(slots=dict(main_hand=self.weapon,body=self.armor)),baseStats=self.data,range=[1,1])
        self.battle=dict(turnId=1,units=[self.hero,self.actor,self.enemy],battlefield=dict(elevations=[[0,0,0]]),
                         equipmentWearPolicy=dict(chanceBasisPoints=10000,loss=1))
        capture_tactics(self.actor,self.data)

    def skill(self,key):
        from app.postgres_game_combat import automatic_turn
        self.actor["automaticPattern"]=dict(version=1,rules=[
            dict(condition="ALWAYS",action="SKILL",actionId=key),dict(condition="ALWAYS",action="END_TURN")])
        automatic_turn(self.battle,self.actor,[self.enemy])
        return self.battle["spectatorActions"][-1]["action"]

    def test_weight_and_weapon(self):
        self.assertEqual(self.actor["maxAp"],7)
        self.assertEqual(self.skill("longsword_cut"),"SKILL")
        self.assertEqual(self.weapon["currentDurability"],0)
        self.assertEqual(self.actor["defense"],6)
        self.assertEqual(self.armor["currentDurability"],7)
        self.assertEqual(self.skill("longsword_cut"),"END_TURN")
        self.assertEqual(self.actor["ap"],4)
        self.assertEqual(self.skill("fire_bolt"),"SKILL")
        self.assertLess(self.enemy["hp"],50)
        self.assertEqual(self.actor["ap"],0)
        self.assertEqual(self.skill("fire_bolt"),"END_TURN")

    def test_healing_log_caps_recovery_at_missing_hp(self):
        from app.postgres_game_battle_view import action_log
        self.battle["id"] = "healing-test"
        self.hero["hp"] = 9
        self.skill("healing_weave")
        event = action_log(self.battle)[-1]
        self.assertEqual((event["actionId"], event["healing"]), ("healing_weave", 1))
        self.assertNotIn("damage", event)

    def test_heal_and_escort(self):
        from app.postgres_game_tactics import hit_target
        self.assertEqual(self.skill("healing_weave"),"SKILL")
        self.assertEqual(self.hero["hp"],10)
        self.assertEqual(self.skill("escort_protect"),"SKILL")
        self.assertEqual(hit_target(self.battle,self.hero),(self.actor,2))
        self.actor["ap"]=7
        self.assertEqual(self.skill("escort_protect"),"END_TURN")
        self.assertEqual(self.skill("escort_rally_guard"),"SKILL")
        self.assertTrue(self.hero["guard"])
        self.assertEqual(self.skill("escort_swap_positions"),"SKILL")
        self.assertEqual(self.actor["position"]["column"],0)
        self.actor["ap"]=7
        self.assertEqual(self.skill("escort_swap_positions"),"END_TURN")

    def sword_field(self):
        from app.postgres_game_tactics import capture_tactics
        # 개편 전 진행 중이던 전투는 v2 동작 사본으로 끝까지 실행한다.
        from app.content_release import collect
        import yaml
        previous = yaml.safe_load(collect()["ledger/skills/actions.yaml"])["data"]["actions"]
        self.data["skills"]["longsword_technique"]=8
        capture_tactics(self.actor,self.data)
        self.actor["battleSkillActions"].update({
            key: value for key, value in previous.items() if value["skillId"] == "longsword_technique"
        })
        self.actor.pop("skillDefenseVersion", None)
        self.actor.pop("swordAttack", None)
        self.battle["battlefield"]=dict(columns=8,rows=3,blocked=[],elevations=[[0]*8 for _ in range(3)])
        return self.battle["battlefield"]

    def test_push_distances_and_obstacles(self):
        from app.postgres_game_tactics import push_destination
        board=self.sword_field()
        def destination():
            return push_destination(self.battle,self.actor,self.enemy,self.enemy)["column"]
        for size,column in (("small",6),("medium",5),("large",4),("huge",3)):
            self.enemy["sizeClass"]=size
            self.assertEqual(destination(),column)
        self.enemy["sizeClass"]="large"
        board["blocked"]=[dict(column=5,row=1)]
        self.assertEqual(destination(),3)
        board["blocked"]=[]
        self.enemy["sizeClass"]="medium"
        board["elevations"][0][4]=2
        self.assertEqual(destination(),3)
        board["elevations"][0][4]=1
        self.assertEqual(destination(),5)
        self.hero["position"]=dict(column=4,row=0)
        self.assertEqual(destination(),3)
        self.hero["hp"]=0
        self.assertEqual(destination(),5)
        self.assertEqual(self.enemy["position"]["column"],2)

    def test_auto_kick_intercept_and_release(self):
        self.sword_field()
        guard=dict(self.enemy,id="guard",position=dict(column=2,row=1),protectingId="enemy",guard=True,defense=2)
        self.enemy["protectedById"]="guard"
        self.battle["units"].append(guard)
        with patch("app.postgres_game_tactics.roll_attack_damage",return_value=3) as roll:
            self.assertEqual(self.skill("longsword_push_kick"),"SKILL")
            self.assertEqual(roll.call_count,1)
            self.assertEqual(roll.call_args.args[1],5)
        self.assertEqual(guard["position"],dict(column=5,row=1))
        self.assertEqual((guard["hp"],self.enemy["hp"],self.actor["ap"]),(47,50,3))
        self.assertNotIn("protectedById",self.enemy)
        self.assertNotIn("protectingId",guard)
        self.assertEqual(self.battle["spectatorActions"][-1]["presentation"]["targetIndex"],3)

    def test_lethal_skill_keeps_rolled_damage(self):
        from app.postgres_game_battle_view import attach_final_action
        self.sword_field()
        self.battle.update(id="sample", units=[self.actor, self.enemy])
        self.enemy["hp"] = 1
        action = SimpleNamespace(type="SKILL", actionId="longsword_push_kick",
                                 targetId="enemy", turnId=1, endTurn=False)
        with patch("app.postgres_game_tactics.roll_attack_damage", return_value=5) as roll:
            self.assertEqual(turn(self.battle, action, dict(hp=20)), "WIN")
            roll.assert_called_once()
        result = {}
        attach_final_action(result, self.battle, "WIN")
        final = result["finalAction"]
        self.assertEqual((final["actionId"], final["damage"]), (action.actionId, 5))
        self.assertNotIn("targetHp", final)

    def test_elastic_shortens_kick_and_hardening_reduces_skill_damage(self):
        self.sword_field()
        self.battle["units"] = [self.actor, self.enemy]
        action = SimpleNamespace(type="SKILL", actionId="longsword_push_kick", targetId="enemy", turnId=1, endTurn=False)
        from copy import deepcopy
        for trait, distance, damage in (("elastic", 2, 10), ("harden", 3, 7)):
            battle = deepcopy(self.battle)
            target = battle["units"][1]
            target.update(worldMutation=trait, hp=20, maxHp=20)
            with patch("app.postgres_game_tactics.roll_attack_damage", return_value=10):
                turn(battle, action, dict(hp=20))
            self.assertEqual((target["position"]["column"], target["hp"]), (2 + distance, 20 - damage))
            self.assertTrue(target["mutationTriggered"])

    def test_manual_kick_and_follow_up(self):
        self.sword_field()
        self.battle["units"]=[self.actor,self.enemy]
        action=SimpleNamespace(type="SKILL",actionId="longsword_push_kick",targetId="enemy",turnId=1,endTurn=False)
        turn(self.battle,action,dict(hp=20))
        self.assertEqual((self.enemy["position"]["column"],self.actor["ap"]),(5,3))
        with self.assertRaises(RuleError):
            turn(self.battle,SimpleNamespace(type="ATTACK",turnId=1,targetId="enemy"),dict(hp=20))

    def test_harass_only_next_ap_recovery(self):
        from app.postgres_game_tactics import recover_ap
        self.sword_field()
        self.enemy.update(ap=1,maxAp=5)
        self.skill("longsword_harassing_cut")
        self.assertEqual(self.enemy["ap"],1)
        recover_ap(self.enemy)
        self.assertEqual(self.enemy["ap"],3)
        recover_ap(self.enemy)
        self.assertEqual(self.enemy["ap"],5)

    def test_fractional_drain_and_single_target(self):
        from app.postgres_game_tactics import execute_skill, exact_hp
        from app.postgres_game_inventory import catalog
        self.sword_field()
        self.actor.update(hp=10,ap=20)
        self.enemy.update(hp=2,hpOffset=60)
        other=dict(self.enemy,id="other",position=dict(column=2,row=1))
        self.battle["units"].append(other)
        key="hunting_draining_bite"
        execute_skill(self.battle,self.actor,catalog()["actions"][key],self.enemy,key)
        self.assertEqual(exact_hp(self.actor),1035)
        self.assertEqual(exact_hp(self.enemy),0)
        self.assertEqual(exact_hp(other),140)

    def test_sweep_and_burst_keep_one_target(self):
        from app.postgres_game_tactics import execute_skill
        from app.postgres_game_inventory import catalog
        self.sword_field()
        self.actor["ap"]=17
        self.enemy.update(hp=100,maxHp=100)
        other=dict(self.enemy,id="other",position=dict(column=2,row=1))
        self.battle["units"].append(other)
        for key in ("longsword_sweep","fire_burst"):
            before=self.enemy["hp"]
            action = self.actor["battleSkillActions"].get(key) or catalog()["actions"][key]
            execute_skill(self.battle,self.actor,action,self.enemy,key)
            self.assertLess(self.enemy["hp"],before)
            self.assertEqual(other["hp"],100)
        self.assertEqual(self.actor["ap"],0)


class MonsterTurns(TestCase):
    def encounter(self, species, variant=None):
        from app.postgres_game_monsters import equip_monster, profiles
        stats = profiles()[2][species]
        hero = dict(id="hero", side="ally", hp=100, maxHp=100, hpOffset=0, defense=1,
                    position=dict(column=0, row=0), range=[1, 1])
        enemy = dict(id="enemy", side="enemy", appearance=species, hp=stats["hp"], maxHp=stats["hp"],
                     defense=stats["defense"], attack=4, range=stats["range"], position=dict(column=1, row=0))
        equip_monster(enemy, species, variant)
        board = dict(columns=8, rows=3, blocked=[], elevations=[[0]*8 for _ in range(3)])
        return dict(turnId=1, units=[hero, enemy], battlefield=board), hero, enemy

    def test_all_profiles_and_variant_species(self):
        from app.postgres_game_monsters import profiles, validate_encounters
        base, variants, stats = profiles()
        self.assertEqual(set(base), set(stats))
        for species in base:
            _, _, enemy = self.encounter(species)
            self.assertGreater(enemy["maxAp"], 0)
        for key, variant in variants.items():
            _, _, enemy = self.encounter(variant["baseSpecies"], key)
            self.assertTrue(enemy["battleSkillActions"])
            self.assertEqual(enemy["monsterVariantId"], key)
        with self.assertRaises(ValueError):
            validate_encounters({"m": dict(speciesId="slime", skillVariantId="beast-elder")})

    def test_multi_step_and_penalty(self):
        battle, hero, enemy = self.encounter("slime")
        enemy.update(position=dict(column=2,row=0), nextTurnApRecoveryPenalty=2)
        data = dict(hp=100)
        turn(battle, SimpleNamespace(type="END_TURN",turnId=1), data)
        self.assertEqual((enemy["position"]["column"], hero["hp"], enemy["ap"]), (1, 100, 1))
        self.assertNotIn("nextTurnApRecoveryPenalty", enemy)
        turn(battle, SimpleNamespace(type="END_TURN",turnId=2), data)
        # 페널티가 끝난 다음 턴에는 슬라임의 장착 액션인 몸통박치기를 쓴다.
        attack = battle["spectatorActions"][-1]
        self.assertEqual((attack["actionId"], attack["apCost"]), ("body_check", 4))
        self.assertEqual((enemy["ap"], hero["hp"], data["hp"]), (0, 96, 96))

    def test_magic_preview_cost_and_health(self):
        from app.postgres_game_monsters import decide
        battle, hero, enemy = self.encounter("giant", "giant-ember-reader")
        battle["damageRandom"] = dict(seed="sample", counter=0)
        self.assertEqual(decide(battle,enemy,[hero])[0][0],"fire_burst")
        hero.update(hp=2,hpOffset=50)
        self.assertEqual(decide(battle,enemy,[hero])[0],"ATTACK")
        enemy["position"]["column"]=2
        self.assertEqual(decide(battle,enemy,[hero])[0][0],"fire_bolt")
        self.assertEqual(battle["damageRandom"]["counter"],0)
        hero.update(hp=100,hpOffset=50)
        data = dict(hp=99,hpFractionHundredths=50,healthPrecisionPolicyVersion=1)
        with patch("app.postgres_game_tactics.roll_attack_damage",return_value=3):
            turn(battle, SimpleNamespace(type="END_TURN",turnId=1), data)
        self.assertEqual((data["hp"],data["hpFractionHundredths"]),(96,50))

    def test_older_ally_keeps_prevalidated_feeding_skill_unless_explicitly_disabled(self):
        from app.postgres_game_tactics import can_use_skill

        skill = dict(apCost=2, requiresFeedingAnatomy=True)
        self.assertTrue(can_use_skill(dict(side="ally"), "bite", skill, 2))
        self.assertFalse(can_use_skill(dict(side="ally", feedingAnatomy=False), "bite", skill, 2))
        self.assertFalse(can_use_skill(dict(side="enemy"), "bite", skill, 2))
        self.assertFalse(can_use_skill(dict(side="enemy", feedingAnatomy=True), "bite", skill, 1))

    def test_monster_and_guard_forecast_share_skill_requirements(self):
        from copy import deepcopy
        from app.escort_ai import attack_options
        from app.postgres_game_monsters import decide
        from app.postgres_game_tactics import skill_choice

        battle, hero, enemy = self.encounter("giant", "giant-sword-keeper")
        key, action = next(iter(enemy["battleSkillActions"].items()))
        enemy.update(battleSkillActions={key: dict(action, requiresFeedingAnatomy=True)})
        weapon = enemy["equipment"]["slots"]["main_hand"]
        for category, anatomy, allowed in [("other", True, False), ("longsword", False, False),
                                          ("longsword", True, True)]:
            weapon.update(category=category)
            enemy.update(feedingAnatomy=anatomy)
            before = deepcopy(battle)
            self.assertEqual(bool(list(attack_options(enemy))), allowed)
            self.assertEqual(bool(skill_choice(battle, enemy, dict(actionId=key))), allowed)
            chosen, _ = decide(battle, enemy, [hero])
            self.assertEqual(chosen[0] if allowed else chosen, key if allowed else "END_TURN")
            self.assertEqual(battle, before)

    def test_healing_priority_and_weapon_break(self):
        from app.postgres_game_monsters import decide
        from app.postgres_game_combat import automatic_turn
        battle, hero, enemy = self.encounter("giant","giant-frost-reader")
        enemy["hp"] = enemy["maxHp"]//2
        self.assertEqual(decide(battle,enemy,[hero])[0][1]["effect"],"healing")
        battle, hero, enemy = self.encounter("giant","giant-sword-keeper")
        enemy["equipment"]["slots"]["main_hand"]["currentDurability"]=1
        battle["equipmentWearPolicy"]=dict(chanceBasisPoints=10000,loss=1)
        self.assertFalse(enemy["basicAttackAvailable"])
        automatic_turn(battle,enemy,[hero])
        self.assertTrue(enemy["basicAttackAvailable"])
        self.assertEqual(enemy["attack"],enemy["unarmedAttack"])
        self.assertEqual(decide(battle,enemy,[hero])[0],"ATTACK")


class TerrainMovementTests(TestCase):
    def board(self, lines, ap=6, **options):
        from app.postgres_game_movement import initialize_movement, surface
        raw = dict(terrain=lines, elevations=["0"*len(line) for line in lines], **options)
        field = dict(columns=len(lines[0]), rows=len(lines), **surface(raw))
        hero = dict(id="a", hp=10, maxHp=10, side="ally", position=dict(column=0,row=0),
                    ap=ap, maxAp=ap, range=[1,1])
        battle = dict(turnId=1, units=[hero], battlefield=field)
        initialize_movement(battle)
        return battle, hero

    def test_cheaper_detour_within_step_limit(self):
        from app.postgres_game_movement import path_to, preview
        from app.postgres_game_movement import MOVEMENT_POLICY
        # 누진 정책 도입 전에 저장한 전장은 지형 비용만으로 우회로를 고른다.
        battle, hero = self.board(["puuuuuup","pppppppp"],9)
        battle["battlefield"].pop(MOVEMENT_POLICY)
        dest = dict(column=7,row=0)
        self.assertEqual(len(path_to(battle,hero,dest)),9)
        option = next(o for o in preview(battle,hero) if o["position"]==dest)
        self.assertEqual(option["expectedApCost"],9)
        hero["ap"]=7
        self.assertEqual(len(path_to(battle,hero,dest)),7)
        self.assertEqual(battle["movementRandom"]["counter"],0)

    def test_progressive_cost_favors_shorter_route(self):
        from app.postgres_game_movement import path_to, preview

        battle, hero = self.board(["puuuuuup", "pppppppp"], 19)
        dest = dict(column=7, row=0)
        # 직행 최소 11, 예상 13.1 AP. 평지 우회는 9칸에 누진 비용 10 AP가 더해진다.
        self.assertEqual(len(path_to(battle, hero, dest)), 7)
        option = next(o for o in preview(battle, hero) if o["position"] == dest)
        self.assertAlmostEqual(option["expectedApCost"], 13.1)
        hero["ap"] = 11
        self.assertEqual(len(path_to(battle, hero, dest)), 7)
        hero["ap"] = 10
        self.assertEqual(path_to(battle, hero, dest), [])
        self.assertEqual(battle["movementRandom"]["counter"], 0)

    def test_charges_stop_and_replay(self):
        from copy import deepcopy
        from app.postgres_game_movement import move
        from app.postgres_game_tactics import recover_ap
        battle, hero = self.board(["puup"],3)
        copy = deepcopy(battle)
        dest = dict(column=3,row=0)
        move(copy,copy["units"][0],dest)
        replay = deepcopy(battle)
        move(replay,replay["units"][0],dest)
        self.assertEqual(copy,replay)
        with patch("app.postgres_game_movement.draw",return_value=0) as draw:
            movement = move(battle,hero,dest)
        self.assertEqual(movement["path"], [dict(column=i, row=0) for i in (1, 2)])
        self.assertEqual(movement["pathFacings"], ["column_positive"] * 2)
        self.assertTrue(movement["movementStopped"])
        self.assertEqual(draw.call_count,2)
        self.assertEqual((hero["position"]["column"],hero["ap"]),(2,-1))
        self.assertTrue(battle["lastMovement"]["movementStopped"])
        recover_ap(hero,battle)
        self.assertEqual(hero["ap"],0)

    def test_bridge_and_ramp(self):
        from app.postgres_game_movement import path_to, move
        start, end = dict(column=0,row=0), dict(column=2,row=0)
        battle, hero = self.board(["pwp","xpx"],bridges=[dict(start=start,end=end,elevation=0)])
        self.assertFalse(path_to(battle,hero,dict(column=1,row=1)))
        move(battle,hero,end)
        self.assertEqual((hero["ap"],battle["movementRandom"]["counter"]),(4,0))
        board=battle["battlefield"]
        board.update(terrainMovementVersion=1,elevations=[[0,0,1],[0,0,0]])
        self.assertFalse(path_to(battle,hero,start))
        board["ramps"]=[dict(start=end,end=dict(column=1,row=0))]
        self.assertEqual(len(path_to(battle,hero,start)),2)

    def test_occupied_cells_and_alternate_spawn(self):
        from app.postgres_game_movement import fit_spawns, path_to
        battle,hero=self.board(["pppxpp","pppppp"])
        enemy=dict(id="e",side="enemy",hp=10,sizeClass="large",position=dict(column=2,row=0))
        battle["units"].append(enemy)
        battle["battlefield"].update(allySpawns=[hero["position"]],
            enemySpawns=[enemy["position"],dict(column=4,row=0)])
        fit_spawns(battle)
        self.assertEqual(enemy["position"]["column"],4)
        self.assertFalse(path_to(battle,hero,dict(column=4,row=1)))
        enemy["hp"]=0
        self.assertTrue(path_to(battle,hero,dict(column=4,row=1)))

    def test_manual_and_auto_charge_same_tile(self):
        from app.postgres_game_combat import player_auto_step
        from app.postgres_game_encounter import Action
        from uuid import uuid4
        battle, hero=self.board(["pup"])
        battle["units"].append(dict(id="e",side="enemy",hp=1,position=dict(column=2,row=0)))
        action=Action(**player_auto_step(battle),battleId=uuid4(),turnId=1,endTurn=False)
        self.assertEqual(action.type,"MOVE")
        self.assertEqual(battle["movementRandom"]["counter"],0)
        with patch("app.postgres_game_movement.draw",return_value=0):
            turn(battle,action,dict(hp=10))
        self.assertEqual(hero["ap"],4)
        self.assertEqual(battle["spectatorActions"][-1]["pathFacings"], ["column_positive"])


class AttackChoiceTests(TestCase):
    def test_guard_health_limits_damage_but_range_uses_original_target(self):
        from copy import deepcopy
        from app.postgres_game_monsters import attack_choice

        actor = dict(position=dict(column=0, row=0), ap=5, attack=4, basicAttackAvailable=True, range=[1, 1])
        target = dict(id="ward", hp=10, defense=0, side="ally", protectedById="guard", position=dict(column=1, row=0))
        guard = dict(id="guard", hp=4, hpOffset=1, defense=0, side="ally", protectingId="ward",
                     position=dict(column=2, row=0))
        battle = dict(units=[target, guard], battlefield=dict(elevations=[[0, 0, 0]]),
                      damageRandom=dict(seed="sample", counter=7))
        skill = dict(apCost=4, minimumRange=1, maximumRange=1, effect="physical_damage",
                     powerBasisPoints=7500, drainBasisPoints=0)
        before = deepcopy(battle)
        chosen = attack_choice(battle, actor, target, dict(light=skill))
        self.assertEqual(chosen.action, ("light", skill, target))
        self.assertEqual(battle, before)
        guard["hpOffset"] = 0
        self.assertEqual(attack_choice(battle, actor, target, dict(light=skill)).action, "ATTACK")

    def test_equal_cost_and_damage_keep_basic_unless_skill_drains(self):
        from app.postgres_game_monsters import attack_choice

        actor = dict(position=dict(column=0, row=0), ap=3, attack=4, basicAttackAvailable=True, range=[1, 1])
        target = dict(position=dict(column=1, row=0), hp=10, defense=0)
        skill = dict(apCost=3, minimumRange=1, maximumRange=1, effect="physical_drain",
                     powerBasisPoints=10000, drainBasisPoints=0)
        self.assertEqual(attack_choice({}, actor, target, dict(bite=skill)).action, "ATTACK")
        skill["drainBasisPoints"] = 1000
        self.assertEqual(attack_choice({}, actor, target, dict(bite=skill)).action, ("bite", skill, target))
