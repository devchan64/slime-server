"""신규 전투의 검술 개방, 미리보기와 실제 공방을 같은 공개 전장으로 검증한다."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch
from contextlib import ExitStack
from uuid import uuid4

from app.battle_commands import Action
from app.domain.swordplay import guard_value
from app.postgres_game_battle_view import skill_options, player_tactics
from app.postgres_game_combat import prepare_action, turn, automatic_turn
from app.postgres_game_movement import follow_path
from app.postgres_game_tactics import capture_tactics, execute_skill, recover_ap, interrupt_step
from app.rule_errors import RuleError


def cell(x, y=1):
    return dict(column=x, row=y)


class SwordplayTests(TestCase):
    def setUp(self):
        self.sword = dict(category='longsword', currentDurability=20, weightG=0)
        self.hero = dict(id='hero', side='ally', hp=100, maxHp=100, defense=0, attack=20,
                         position=cell(1), range=[1, 1], equipment=dict(slots=dict(main_hand=self.sword)))
        self.enemy = dict(id='foe', side='enemy', hp=100, maxHp=100, defense=0, attack=20,
                          position=cell(2), range=[1, 1], equipment=dict(slots={}))
        self.battle = dict(id=str(uuid4()), turnId=1, status='ACTIVE', participants=['hero'],
                           units=[self.hero, self.enemy], battlefield=dict(columns=5, rows=3, blocked=[],
                           elevations=[[0]*5 for _ in range(3)]))
        self.learn(16, 1)

    def test_tactics_exposes_only_active_participant_snapshot_slots(self):
        slots = ["longsword_cut", "body_check"]
        self.hero["battleActionLoadout"] = slots
        before = deepcopy(self.battle)
        view = player_tactics(self.battle, self.hero, "hero", [], arrivals=[])
        self.assertEqual(view["battleActionLoadout"], slots)
        view["battleActionLoadout"].clear()
        self.assertEqual(self.battle, before)
        self.assertNotIn("battleActionLoadout", player_tactics(self.battle, self.hero, "other", []))
        self.assertNotIn("battleActionLoadout", player_tactics(self.battle, self.enemy, "hero", []))
        self.hero["battleActionLoadout"] = []
        self.assertEqual(player_tactics(self.battle, self.hero, "hero", [], arrivals=[])["battleActionLoadout"], [])

    def world_fighter(self, category, slots, physical=1):
        self.sword['category'] = category
        self.hero.pop('basicAttackAvailable', None)
        capture_tactics(self.hero, dict(openWorldOnly=True, playMode='WORLD_STORY',
            attributes=dict(body=5, spirit=5), skills=dict(physical_activity=physical, longsword_technique=16),
            battleActionLoadout=slots))
        self.battle.update(worldFinishes={}, drops=dict(materials=[dict(chanceBasisPoints=1000)]),
                           dissectionSnapshot=dict(level=1, learned=True, usable=True))

    def test_world_weapons_allow_basic_and_preserve_without_cut(self):
        for category in ('longsword', 'staff'):
            for slots in ([], ['longsword_cut']):
                with self.subTest(category=category, slots=slots):
                    self.world_fighter(category, slots)
                    view = player_tactics(self.battle, self.hero, 'hero', [], arrivals=[])
                    self.assertTrue(view['attacks'])
                    self.assertTrue(view['preserveStrike']['targets'])
                    for key, cost in ((None, view['basicAttackApCost']), ('preserve_strike', 4)):
                        command = Action(type='ATTACK', actionId=key, targetId='foe', turnId=1,
                                         battleId=self.battle['id'], endTurn=False)
                        self.assertEqual(prepare_action(self.battle, command).fixed_cost, cost)
        self.sword['currentDurability'] = 0
        self.world_fighter('longsword', [])
        self.assertFalse(self.hero['basicAttackAvailable'])
        self.sword['currentDurability'] = 20
        self.world_fighter('staff', [], physical=0)
        view = player_tactics(self.battle, self.hero, 'hero', [], arrivals=[])
        self.assertFalse(view['attacks'])
        self.assertNotIn('preserveStrike', view)

    def test_world_guard_cannot_replace_an_attack_or_use_a_staff(self):
        from app.postgres_game_combat import player_auto_step, world_auto_stalled
        from app.postgres_game_tactics import meets_skill_requirements
        for category in ('staff', 'longsword'):
            self.world_fighter(category, ['longsword_guard'])
            self.assertEqual(player_auto_step(self.battle)['type'], 'ATTACK')
        self.sword['category'] = 'staff'
        guard = self.hero['battleSkillActions']['longsword_guard']
        guard.pop('requiredEquipment', None)
        before = deepcopy(self.battle)
        self.assertFalse(meets_skill_requirements(self.hero, 'longsword_guard', guard))
        with self.assertRaises(RuleError):
            prepare_action(self.battle, self.command('longsword_guard'))
        with self.assertRaises(ValueError):
            execute_skill(self.battle, self.hero, guard, self.hero, 'longsword_guard')
        self.assertEqual(before, self.battle)
        self.hero['basicAttackAvailable'] = False
        command = player_auto_step(self.battle)
        self.assertEqual(command['type'], 'END_TURN')
        self.assertTrue(world_auto_stalled(self.battle, command))
        self.world_fighter('staff', ['body_check', 'longsword_guard'])
        self.hero['basicAttackAvailable'] = False
        command = player_auto_step(self.battle)
        self.assertEqual(command['actionId'], 'body_check')
        self.assertFalse(world_auto_stalled(self.battle, command))
        self.hero['ap'] = 0
        self.assertFalse(world_auto_stalled(self.battle, player_auto_step(self.battle)))

    def test_world_worker_stops_before_charging_an_unplayable_turn(self):
        from app import postgres_game_auto as worker
        self.world_fighter('longsword', ['longsword_guard'])
        self.hero.update(basicAttackAvailable=False, automaticPlay=True)
        self.battle.update(version=1, format=worker.FORMAT, mapId='sample',
                           autoPlay=dict(nextAt=0, connection='live', generation=1))
        player = dict(id='hero', channel='sample', active=False,
                      data=dict(openWorldOnly=True, playMode='WORLD_STORY', fp=10))
        channel = dict(map_definition_id='sample', data=dict(status=worker.game_states.CHANNEL_OPEN))
        db = Mock()
        db.execute.return_value.fetchone.side_effect = [player, channel, dict(data=self.battle), (1,)]
        fields = dict(sample=dict(name='sample'))
        with ExitStack() as stack:
            for owner, name, value in (
                (worker.world_fields, 'for_player', fields), (worker, 'compatible_battle', self.battle),
                (worker, 'database_time', 1), (worker.world_season, 'active', True),
                (worker.account_field_points, 'lock_battle_account', True), (worker, 'publish', None),
            ):
                stack.enter_context(patch.object(owner, name, return_value=value))
            perform = stack.enter_context(patch.object(worker, 'perform'))
            persist = stack.enter_context(patch.object(worker, 'persist_battle'))
            row = dict(pid='hero', channel='sample', id=self.battle['id'], version=1)
            self.assertTrue(worker.advance(db, fields, row))
            perform.assert_not_called()
            persist.assert_called_once()
        self.assertNotIn('autoPlay', self.battle)
        self.assertFalse(self.hero['automaticPlay'])
        self.assertEqual((self.battle['turnId'], player['data']['fp']), (1, 10))

    def learn(self, level, physical):
        capture_tactics(self.hero, dict(attributes=dict(body=5, spirit=5),
                        skills=dict(physical_activity=physical, longsword_technique=level),
                        battleSkillLoadout=['longsword_technique']))
        self.actions = self.hero['battleSkillActions']

    def command(self, key, target=None, position=None):
        return Action(type='SKILL', actionId=key, targetId=target, turnId=1,
                      battleId=self.battle['id'], position=position, endTurn=False)

    def options(self):
        return {action['actionId']: action['targets'] for action in skill_options(self.battle, self.hero)}

    def restore_legacy_watch(self):
        """이전 전투에서만 길목 지정과 요격을 재현한다."""
        self.actions['longsword_point'] = dict(
            self.actions['longsword_return_wind'], name='검끝 겨누기', requiredLevel=16,
            apCost=4, growthBasisPoints=90, powerBasisPoints=9000)
        self.actions['longsword_point'].pop('restAfterParry', None)

    def restore_legacy_cut(self, level=16):
        """폐기 전 전투에 저장된 돌려베기 사본을 재현한다."""
        self.actions['longsword_turn_cut'] = dict(
            self.actions['longsword_cut'], name='돌려베기', requiredLevel=9, apCost=4,
            growthBasisPoints=75, powerBasisPoints=7500 + 75 * (level - 9))

    def test_retired_actions_are_unavailable_in_new_battles(self):
        from app.postgres_game_combat import player_auto_step

        self.learn(40, 0)
        self.enemy['guard'] = True
        self.battle['units'].append(dict(self.enemy, id='other', position=cell(1, 0)))
        self.assertEqual(set(self.actions), {
            'longsword_cut', 'longsword_guard', 'longsword_wind_path', 'longsword_return_wind'})
        self.assertNotIn('pointCells', player_tactics(self.battle, self.hero, 'hero', [], arrivals=[]))
        before = deepcopy(self.battle)
        for key, position in [('longsword_turn_cut', cell(1, 0)), ('longsword_disengage', None),
                              ('longsword_point', cell(1, 2))]:
            self.assertNotIn(key, self.options())
            with self.assertRaises(RuleError):
                turn(self.battle, self.command(key, 'foe', position), dict(hp=100))
            self.assertEqual(self.battle, before)
        self.hero['automaticPattern'] = dict(version=1, rules=[
            dict(action='SKILL', condition='ALWAYS', actionId='longsword_turn_cut'),
            dict(action='SKILL', condition='ALWAYS', actionId='longsword_disengage'),
            dict(action='SKILL', condition='ALWAYS', actionId='longsword_point'),
            dict(action='END_TURN', condition='ALWAYS'),
        ])
        self.assertEqual(player_auto_step(self.battle)['type'], 'END_TURN')

    def test_attack_power_reduction_keeps_fractional_growth_until_the_last_step(self):
        self.learn(1, 0)
        self.assertEqual(self.actions['longsword_cut']['powerBasisPoints'], 9900)
        self.learn(3, 0)
        self.assertEqual(self.actions['longsword_wind_path']['powerBasisPoints'], 7200)
        for level, power in [(6, 6750), (7, 6817), (8, 6885)]:
            self.learn(level, 0)
            self.assertEqual(self.actions['longsword_return_wind']['powerBasisPoints'], power)

    def test_levels_and_guard_caps(self):
        for level, expected in [(1,1), (2,2), (3,3), (5,3), (6,4), (8,4), (9,4), (12,4), (15,4), (16,4)]:
            self.learn(level, 0)
            self.assertEqual(len(self.actions), expected)
        self.assertEqual([a['powerBasisPoints'] for a in self.actions.values()],
                         [11385,5700,8136,7425])
        self.assertEqual(self.hero['swordAttack'],20)
        self.learn(40,40)
        self.assertEqual(self.actions['physical_guard']['powerBasisPoints'],4500)
        self.assertEqual(self.actions['longsword_guard']['powerBasisPoints'],6500)

    def test_guard_permission_and_expiry(self):
        self.learn(1,0)
        before = deepcopy(self.battle)
        for action in (Action(type='GUARD', turnId=1, battleId=self.battle['id']),
                       self.command('physical_guard'),self.command('longsword_guard')):
            with self.assertRaises(RuleError):
                turn(self.battle, action, dict(hp=100))
        self.assertEqual(self.battle,before)
        self.learn(2,1)
        def tactics():
            return player_tactics(self.battle,self.hero,'hero',[],arrivals=[])
        self.assertEqual(tactics()['guardActionId'],'longsword_guard')
        with self.assertRaises(RuleError):
            prepare_action(self.battle,self.command('physical_guard'))
        self.sword['currentDurability']=0
        self.assertEqual(tactics()['guardActionId'],'physical_guard')
        turn(self.battle,self.command('physical_guard'),dict(hp=100))
        self.assertEqual(self.hero['hp'],86)
        self.assertEqual(self.battle['turnId'],2)
        self.assertFalse(guard_value(self.hero))

    def test_sword_guard_and_disengage(self):
        self.learn(2,1)
        turn(self.battle,self.command('longsword_guard'),dict(hp=100))
        self.assertEqual(self.hero['hp'],90)
        self.learn(12,1)
        self.actions['longsword_disengage'] = dict(
            self.actions['longsword_cut'], name='칼 빼어 베기', requiredLevel=12, apCost=4,
            growthBasisPoints=95, powerBasisPoints=9500, bypassGuard=True)
        self.assertFalse(self.options()['longsword_disengage'])
        self.enemy.update(guard=True,defense=2)
        damage=self.options()['longsword_disengage'][0]['damage']
        self.assertEqual(damage,17)
        execute_skill(self.battle,self.hero,self.actions['longsword_disengage'],self.enemy,'longsword_disengage')
        self.assertTrue(self.enemy['guard'])
        self.assertEqual(self.enemy['hp'],100-damage)

    def test_thrust_needs_clear_line(self):
        self.enemy['position']=cell(3)
        self.assertTrue(self.options()['longsword_wind_path'])
        self.battle['battlefield']['blocked']=[cell(2)]
        self.assertFalse(self.options()['longsword_wind_path'])
        self.battle['battlefield']['blocked']=[]
        self.enemy['position']=cell(2,2)
        self.assertFalse(self.options()['longsword_wind_path'])

    def test_legacy_double_cut_costs_once_and_rejects_opposite(self):
        self.restore_legacy_cut()
        other=dict(self.enemy,id='other',position=cell(0))
        self.battle['units'].append(other)
        self.assertFalse(self.options()['longsword_turn_cut'])
        other['position']=cell(1,0)
        self.assertEqual(self.options()['longsword_turn_cut'][0]['secondTargetIds'],['other'])
        self.hero['ap'] = 5
        turn(self.battle,self.command('longsword_turn_cut','foe',cell(1,0)),dict(hp=100))
        self.assertEqual(self.hero['ap'], 1)
        self.assertEqual([self.enemy['hp'],other['hp']],[84,84])
        self.assertEqual(len(self.battle['spectatorActions']),2)

    def test_double_cut_budget_uses_snapshot_cost(self):
        self.learn(9, 1)
        self.restore_legacy_cut(9)
        self.battle['units'].append(dict(self.enemy, id='other', position=cell(1, 0)))
        command = self.command('longsword_turn_cut', 'foe', cell(1, 0))
        self.hero['ap'] = 3
        before = deepcopy(self.battle)
        with self.assertRaises(RuleError):
            turn(self.battle, command, dict(hp=100))
        self.assertEqual(self.battle, before)
        self.hero['ap'] = 4
        option = next(entry for entry in skill_options(self.battle, self.hero)
                      if entry['actionId'] == 'longsword_turn_cut')
        self.assertEqual(option['apCost'], 4)
        self.assertEqual(prepare_action(self.battle, command).secondary_index, 2)
        # 기존 전투는 개시 시 저장한 비용을 유지한다.
        self.actions['longsword_turn_cut']['apCost'] = 5
        with self.assertRaises(RuleError):
            prepare_action(self.battle, command)

    def test_parry_finishes_turn_and_counters_once(self):
        self.enemy['equipment']['slots']['main_hand']=dict(self.sword)
        self.enemy['hp']=1
        self.assertEqual(turn(self.battle,self.command('longsword_return_wind','foe'),dict(hp=100)),'WIN')
        self.assertEqual(self.hero['hp'],94)
        self.assertEqual(self.enemy['hp'],0)
        self.assertNotIn('parryTargetId',self.hero)

    def test_legacy_watch_cell_interrupts_voluntary_movement(self):
        self.restore_legacy_watch()
        self.enemy.update(position=cell(3),ap=5,maxAp=5)
        with self.assertRaises(RuleError):
            prepare_action(self.battle,self.command('longsword_point',position=cell(3)))
        plan=prepare_action(self.battle,self.command('longsword_point',position=cell(2)))
        execute_skill(self.battle,self.hero,self.actions['longsword_point'],None,'longsword_point',cell=plan.cell)
        move=follow_path(self.battle,self.enemy,[cell(2),cell(2,0)], after_step=interrupt_step)
        self.assertTrue(move['movementStopped'])
        self.assertEqual(self.enemy['position'],cell(2))
        self.assertEqual(self.enemy['hp'],82)
        self.assertNotIn('watchCell',self.hero)
        self.enemy.update(combatSkillPolicy=1, basicAttackAvailable=True, battleSkillActions={})
        automatic_turn(self.battle,self.enemy,[self.hero])
        self.assertEqual(self.hero['hp'],80)
        recover_ap(self.enemy,self.battle)
        self.assertNotIn('movementLocked',self.enemy)

    def test_wrong_target_spends_parry_without_preventing_damage(self):
        self.enemy['equipment']['slots']['main_hand']=dict(self.sword)
        friend=dict(self.hero,id='friend',position=cell(3))
        self.battle['units'].append(friend)
        execute_skill(self.battle,self.hero,self.actions['longsword_return_wind'],self.enemy,'longsword_return_wind')
        automatic_turn(self.battle,self.enemy,[friend])
        self.assertNotIn('parryTargetId',self.hero)
        self.assertEqual(friend['hp'],80)
        self.assertEqual(self.enemy['hp'],100)

    def test_legacy_failed_double_keeps_both_targets_and_ap(self):
        self.restore_legacy_cut()
        other=dict(self.enemy,id='other',position=cell(1,0))
        self.battle['units'].append(other)
        before=deepcopy(self.battle)
        with self.assertRaises(RuleError):
            turn(self.battle,self.command('longsword_turn_cut','foe',cell(2)),dict(hp=100))
        self.assertEqual(self.battle,before)

    def test_occupied_line_and_broken_sword(self):
        self.enemy['position']=cell(3)
        self.battle['units'].append(dict(self.hero,id='friend',position=cell(2)))
        self.assertFalse(self.options()['longsword_wind_path'])
        self.sword['currentDurability']=0
        self.assertFalse(self.hero['basicAttackAvailable'])
        self.assertFalse(any(self.options().values()))

    def test_parry_rests_one_turn_and_preserves_old_snapshots(self):
        self.enemy['equipment']['slots']['main_hand'] = dict(self.sword)
        parry = self.actions['longsword_return_wind']
        execute_skill(self.battle, self.hero, parry, self.enemy, 'longsword_return_wind')
        recover_ap(self.hero, self.battle)
        self.assertFalse(self.options()['longsword_return_wind'])
        self.assertTrue(self.options()['longsword_cut'])
        before = deepcopy(self.battle)
        with self.assertRaises(RuleError):
            prepare_action(self.battle, self.command('longsword_return_wind', 'foe'))
        self.assertEqual(self.battle, before)
        recover_ap(self.hero, self.battle)
        self.assertTrue(self.options()['longsword_return_wind'])
        parry.pop('restAfterParry')
        execute_skill(self.battle, self.hero, parry, self.enemy, 'longsword_return_wind')
        recover_ap(self.hero, self.battle)
        self.assertTrue(self.options()['longsword_return_wind'])

    def test_legacy_pair_selection_and_automatic_second_target(self):
        self.restore_legacy_cut()
        from app.postgres_game_monsters import attack_choice
        self.hero['ap'] = 6
        weak = dict(self.enemy, id='armored', position=cell(1, 0), defense=50)
        exposed = dict(self.enemy, id='exposed', position=cell(1, 2), hp=12)
        self.battle['units'].extend([weak, exposed])
        attacks = {key: self.actions[key] for key in ('longsword_cut', 'longsword_turn_cut')}
        before = deepcopy(self.battle)
        chosen = attack_choice(self.battle, self.hero, self.enemy, attacks)
        self.assertEqual(self.battle, before)
        self.assertEqual(chosen.action_id, 'longsword_turn_cut')
        execute_skill(self.battle, self.hero, attacks[chosen.action_id], self.enemy, chosen.action_id)
        self.assertEqual(exposed['hp'], 0)
        self.assertEqual(weak['hp'], 100)

    def test_legacy_pair_keeps_guard_when_no_kill_is_possible(self):
        self.restore_legacy_cut()
        from app.postgres_game_monsters import attack_choice
        self.hero['ap'] = 3
        self.battle['units'].append(dict(self.enemy, id='second', position=cell(1, 0)))
        attacks = {'longsword_cut': self.actions['longsword_cut']}
        self.assertIsNone(attack_choice(self.battle, self.hero, self.enemy, attacks))
        self.enemy['hp'] = 1
        self.assertEqual(attack_choice(self.battle, self.hero, self.enemy, attacks).action_id, 'longsword_cut')

    def test_legacy_double_hit_warns_both_snails_and_ticks_poison_once(self):
        self.restore_legacy_cut()
        from app.domain import spore_snail
        self.enemy.update(appearance=spore_snail.SPECIES)
        other = dict(self.enemy, id='other', position=cell(1, 0))
        self.battle['units'].append(other)
        self.hero[spore_snail.POISON] = 2
        turn(self.battle, self.command('longsword_turn_cut', 'foe', cell(1, 0)), dict(hp=100))
        self.assertEqual(self.hero[spore_snail.POISON], 1)
        for unit in (self.enemy, other):
            self.assertEqual(unit[spore_snail.PHASE], spore_snail.WARNING)

    def test_legacy_auto_pattern_chooses_exposed_secondary_but_manual_target_wins(self):
        self.restore_legacy_cut()
        from app.postgres_game_combat import player_auto_step
        armored = dict(self.enemy, id='x-armor', position=cell(1, 0), defense=50)
        exposed = dict(self.enemy, id='z-exposed', position=cell(1, 2), hp=12)
        self.battle['units'].extend([armored, exposed])
        self.hero.update(automaticPattern=dict(version=1, rules=[
            dict(action='SKILL', condition='ALWAYS', actionId='longsword_turn_cut'),
            dict(action='END_TURN', condition='ALWAYS'),
        ]))
        before = deepcopy(self.battle)
        self.assertEqual(player_auto_step(self.battle)['position'], exposed['position'])
        self.assertEqual(self.battle, before)
        turn(self.battle, self.command('longsword_turn_cut', 'foe', armored['position']), dict(hp=100))
        self.assertEqual((armored['hp'], exposed['hp']), (99, 12))

    def test_auto_cuts_only_when_enemy_cannot_pay_for_an_attack(self):
        from app.postgres_game_combat import player_auto_step

        self.hero['ap'] = 3
        self.enemy.update(equipment=deepcopy(self.hero['equipment']), ap=0, maxAp=5,
                          basicAttackAvailable=False, battleSkillActions=deepcopy(self.actions))
        self.battle.update(apRecoveryPolicyVersion=2, recoveryBasisPoints=5000)
        before = deepcopy(self.battle)
        self.assertEqual(player_auto_step(self.battle)['actionId'], 'longsword_cut')
        self.assertEqual(self.battle, before)
        self.assertTrue(self.options()['longsword_return_wind'])

        self.enemy['ap'] = 1
        self.assertEqual(player_auto_step(self.battle)['actionId'], 'longsword_return_wind')
        self.enemy['ap'] = 0
        self.enemy['basicAttackAvailable'] = True
        self.battle['basicAttackApCost'] = 2
        self.assertEqual(player_auto_step(self.battle)['actionId'], 'longsword_return_wind')
        self.enemy['basicAttackAvailable'] = False
        self.enemy['battleSkillActions']['longsword_cut']['apCost'] = 2
        self.assertEqual(player_auto_step(self.battle)['actionId'], 'longsword_return_wind')

    def test_auto_defends_counters_and_approaches(self):
        from app.postgres_game_combat import player_auto_step
        self.enemy['equipment'] = deepcopy(self.hero['equipment'])
        self.hero['ap'] = 3
        self.assertEqual(player_auto_step(self.battle)['actionId'], 'longsword_return_wind')
        self.hero['ap'] = 1
        self.assertEqual(player_auto_step(self.battle)['actionId'], 'longsword_guard')
        self.hero['ap'] = 4
        self.enemy['position'] = cell(4)
        command = player_auto_step(self.battle)
        self.assertEqual(command['type'], 'MOVE')
        self.enemy.update(position=cell(2), hp=6)
        self.battle['units'].append(dict(self.enemy, id='second', position=cell(1, 0)))
        self.hero['ap'] = 5
        self.assertEqual(player_auto_step(self.battle)['actionId'], 'longsword_cut')

    def test_blocker_distinguishes_recovery_budget_requirement_and_target(self):
        def parry():
            return next(entry for entry in skill_options(self.battle, self.hero)
                        if entry['actionId'] == 'longsword_return_wind')
        self.assertTrue(parry()['targets'])
        self.enemy['position'] = cell(4)
        self.assertEqual(parry()['unavailableReason'], 'target')
        self.assertEqual(parry()['restTurns'], 1)
        self.hero['ap'] = 1
        self.assertEqual(parry()['unavailableReason'], 'ap')
        self.sword['currentDurability'] = 0
        self.assertEqual(parry()['unavailableReason'], 'requirements')
        self.hero['parryRecovery'] = 1
        self.assertEqual(parry()['unavailableReason'], 'recovery')

    def test_auto_saves_ap_if_guard_would_prevent_recovery(self):
        from app.postgres_game_combat import player_auto_step
        self.enemy["range"] = [1, 2]  # 원거리 공격에는 되바람을 예약하지 않는다.
        self.hero.update(ap=2, maxAp=3)
        self.battle.update(apRecoveryPolicyVersion=2, recoveryBasisPoints=5000)
        self.assertEqual(player_auto_step(self.battle)['type'], 'END_TURN')
        recover_ap(self.hero, self.battle)
        self.assertEqual(player_auto_step(self.battle)['actionId'], 'longsword_cut')

    def test_legacy_auto_does_not_repeat_missed_watch_or_watch_blocked_line(self):
        self.restore_legacy_watch()
        from app.swordplay_ai import sword_choice
        self.enemy['position'] = cell(4)
        self.battle['battlefield']['blocked'] = [cell(3)]
        self.assertIsNone(sword_choice(self.battle, self.hero))
        self.battle['battlefield']['blocked'] = []
        watch = sword_choice(self.battle, self.hero)
        execute_skill(self.battle, self.hero, watch[1], self.hero, watch[0], cell=cell(2))
        recover_ap(self.hero, self.battle)
        self.assertIsNone(sword_choice(self.battle, self.hero))
        self.assertTrue(player_tactics(self.battle, self.hero, 'hero', [], arrivals=[])['pointCells'])


    def test_wind_path_hits_nearest_first_for_one_cost(self):
        self.learn(3, 1)
        far = dict(self.enemy, id='far', position=cell(3))
        self.battle['units'].append(far)
        ap = self.hero['ap']
        options = self.options()['longsword_wind_path']
        self.assertEqual(len(options), 2)
        for option in options:
            self.assertEqual(option['affectedTargetIds'], ['foe', 'far'])
            self.assertEqual(option['affectedCells'], [cell(2), cell(3)])
        turn(self.battle, self.command('longsword_wind_path', 'far'), dict(hp=100))
        self.assertEqual((self.enemy['hp'], far['hp'], self.hero['ap']), (88, 88, ap - 3))

        self.assertEqual([event['presentation']['targetIndex'] for event in self.battle['spectatorActions']], [1, 2])

    def test_large_enemy_only_takes_one_hit(self):
        self.learn(3, 1)
        self.enemy['sizeClass'] = 'large'
        option, = self.options()['longsword_wind_path']
        self.assertEqual(option['affectedTargetIds'], ['foe'])
        self.assertEqual(option['affectedCells'], [cell(2), cell(3)])
        turn(self.battle, self.command('longsword_wind_path', 'foe'), dict(hp=100))
        self.assertEqual(self.enemy['hp'], 85)

    def test_wind_path_single_and_blocked(self):
        self.learn(3, 1)
        self.enemy['position'] = cell(3)
        self.battle['battlefield']['blocked'] = [cell(2)]
        before = deepcopy(self.battle)
        with self.assertRaises(RuleError):
            prepare_action(self.battle, self.command('longsword_wind_path', 'foe'))
        self.assertEqual(self.battle, before)
        self.battle['battlefield']['blocked'] = []
        self.battle['units'].append(dict(self.hero, id='friend', position=cell(2)))
        self.assertFalse(self.options()['longsword_wind_path'])
        self.battle['units'].pop()
        turn(self.battle, self.command('longsword_wind_path', 'foe'), dict(hp=100))
        self.assertEqual(self.enemy['hp'], 85)

    def test_return_wind_melee_ranged_and_fatal(self):
        from app.postgres_game_combat import strike
        for reach, hp, remaining, enemy_hp in [(1, 100, 94, 86), (2, 100, 80, 100), (1, 6, 0, 100)]:
            self.learn(6, 1)
            self.hero['hp'] = hp
            self.enemy.update(range=[1, reach], hp=100)
            execute_skill(self.battle, self.hero, self.actions['longsword_return_wind'], self.enemy,
                          'longsword_return_wind')
            strike(self.battle, self.enemy, self.hero)
            self.assertEqual((self.hero['hp'], self.enemy['hp']), (remaining, enemy_hp))

    def test_return_wind_only_reacts_to_direct_skill(self):
        for key, expected in [('longsword_cut', 86), ('longsword_wind_path', 100)]:
            self.learn(6, 1)
            self.hero['hp'] = 100
            self.enemy.update(ap=5, hp=100)
            execute_skill(self.battle, self.hero, self.actions['longsword_return_wind'], self.enemy,
                          'longsword_return_wind')
            execute_skill(self.battle, self.enemy, self.actions[key], self.hero, key)
            self.assertEqual(self.enemy['hp'], expected)
            self.assertNotIn('parryTargetId', self.hero)

    def test_old_battle_keeps_full_parry(self):
        from app.postgres_game_combat import strike
        self.enemy['equipment'] = deepcopy(self.hero['equipment'])
        old = self.actions['longsword_parry'] = self.actions.pop('longsword_return_wind')
        execute_skill(self.battle, self.hero, old, self.enemy, 'longsword_parry')
        strike(self.battle, self.enemy, self.hero)
        self.assertEqual((self.hero['hp'], self.enemy['hp']), (100, 85))

    def test_monster_return_wind_reserves_last_attack_and_ends_turn(self):
        from app.postgres_game_monsters import decide
        from app.postgres_game_combat import can_continue_enemy_turn

        actor = self.hero
        actor.update(combatSkillPolicy=1, monsterActionPolicy=1, ap=4)
        actor["battleSkillActions"] = {key: self.actions[key] for key in
            ("longsword_cut", "longsword_return_wind", "longsword_guard")}
        self.enemy.update(basicAttackAvailable=True, battleSkillActions={})

        def choose():
            return decide(self.battle, actor, [self.enemy])[0][0]

        before = deepcopy(self.battle)
        self.assertEqual(choose(), "longsword_return_wind")
        self.assertEqual(self.battle, before)
        actor.pop("monsterActionPolicy")
        self.assertEqual(choose(), "longsword_cut")
        actor.update(monsterActionPolicy=1)
        actor.update(ap=6)
        self.assertEqual(choose(), "longsword_cut")
        actor.update(ap=4, parryRecovery=1)
        self.assertEqual(choose(), "longsword_cut")
        actor.update(parryRecovery=0)
        self.enemy.update(hp=1)
        self.assertEqual(choose(), "longsword_cut")
        self.enemy.update(hp=100, range=[1, 2])
        self.assertEqual(choose(), "longsword_cut")
        self.enemy.update(range=[1, 1])
        automatic_turn(self.battle, actor, [self.enemy])
        self.assertEqual(actor["parryTargetId"], "foe")
        self.assertEqual(actor["ap"], 1)
        self.assertFalse(can_continue_enemy_turn(self.battle, actor, 4))


class ActionLoadoutTests(TestCase):
    def setUp(self):
        self.data = dict(mode='FIELD', version=1, attributes=dict(body=5, spirit=5), skills=dict(physical_activity=1, longsword_technique=16),
                         battleSkillLoadout=['longsword_technique'])

    def equip(self, actions):
        from app.application.encounters import configure_skills
        from app.battle_commands import Loadout
        from app.domain.game_states import COMMAND_LOADOUT

        command = Loadout(requestId=uuid4(), expectedVersion=1, skillIds=['longsword_technique'] if actions else [],
                          actionIds=actions)
        configure_skills(self.data, command, COMMAND_LOADOUT)

    def available(self):
        unit = dict(equipment=dict(slots={}))
        capture_tactics(unit, self.data)
        return set(unit['battleSkillActions'])

    def test_old_slots_preserved_without_rewriting_pattern(self):
        from app.postgres_game_support import current_pattern
        self.data['battleActionLoadout'] = ['longsword_parry', 'longsword_thrust']
        self.data['automaticPattern'] = dict(version=1, rules=[
            dict(action='SKILL', condition='ALWAYS', actionId='longsword_thrust')])
        before = deepcopy(self.data)
        self.assertEqual(self.available(), {'physical_guard', 'longsword_wind_path', 'longsword_return_wind'})
        self.assertIsNone(current_pattern(self.data))
        self.assertEqual(self.data, before)

    def test_legacy_then_selected_actions_and_clear(self):
        self.assertIn('longsword_guard', self.available())
        self.equip(['longsword_wind_path', 'longsword_cut'])
        self.assertEqual(self.data['battleActionLoadout'], ['longsword_wind_path', 'longsword_cut'])
        self.assertEqual(self.available(), {'physical_guard', 'longsword_wind_path', 'longsword_cut'})
        self.equip([])
        self.assertEqual(self.available(), {'physical_guard'})

    def test_invalid_slots_preserve_previous_selection(self):
        self.equip(['longsword_cut'])
        previous = deepcopy(self.data)
        for actions in (['physical_guard'], ['unknown'], ['fire_bolt'], ['longsword_cut'] * 2):
            with self.assertRaises(RuleError):
                self.equip(actions)
            self.assertEqual(self.data, previous)

    def test_automatic_pattern_cannot_choose_unmounted_action(self):
        from app.application.encounters import configure_skills
        from app.battle_commands import Pattern
        from app.domain.game_states import COMMAND_PATTERN

        self.equip(['longsword_cut'])
        command = Pattern(requestId=uuid4(), expectedVersion=1, pattern=dict(version=1,
            rules=[dict(condition='ALWAYS', action='SKILL', actionId='longsword_wind_path'),
                   dict(condition='ALWAYS', action='END_TURN')]))
        with self.assertRaises(RuleError):
            configure_skills(self.data, command, COMMAND_PATTERN)
        self.assertNotIn('automaticPattern', self.data)
