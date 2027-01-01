"""공통 지원 마법의 성장, 전투 상태와 몬스터 자동 사용을 검증한다."""
from copy import deepcopy
from unittest import TestCase
from types import SimpleNamespace
from uuid import uuid4

from app.postgres_game_economy import cards, card_command
from app.postgres_game_progression import next_skill_shortfalls
from app.postgres_game_monsters import decide

from app.battle_commands import Action
from app.domain import support_magic as magic
from app.domain.skill_growth import level_requirements
from app.postgres_game_battle_view import skill_options, basic_options
from app.postgres_game_combat import automatic_turn, strike, turn
from app.postgres_game_inventory import catalog
from app.postgres_game_monsters import equip_monster
from app.postgres_game_tactics import capture_tactics, execute_skill


class SupportMagicTests(TestCase):
    def setUp(self):
        self.actor = dict(id="hero", side="ally", hp=100, maxHp=100, attack=10, defense=0,
                          position=dict(column=1, row=1), range=[1, 1], equipment=dict(slots={}),
                          basicAttackAvailable=True)
        self.enemy = dict(self.actor, id="enemy", side="enemy", position=dict(column=2, row=1))
        self.battle = dict(units=[self.actor, self.enemy], turnId=1, battlefield=dict(
            columns=5, rows=3, blocked=[], elevations=[[0]*5 for _ in range(3)]))
        self.load(1)

    def load(self, tier):
        capture_tactics(self.actor, dict(attributes=dict(body=10, spirit=8),
            skills=dict(physical_activity=1, enhancement_magic=7, weakening_magic=7),
            battleActionLoadout=[f"enhancement_magic_{tier}", f"weakening_magic_{tier}"]))

    def test_growth_and_targets(self):
        for skill in magic.SKILLS.values():
            for level in range(1, 9):
                self.assertEqual(level_requirements(catalog()["skillIndex"], skill, level),
                    dict(intellect=[2,2,2,3,3,3,4,4][level-1], spirit=max(2,level-1)))
        for tier in (1,2,3):
            self.load(tier)
            options = skill_options(self.battle, self.actor)
            for effect, expected in [(magic.BARRIER, "hero"), (magic.WEAKNESS, "enemy")]:
                option = next(item for item in options if item["effect"] == effect)
                self.assertEqual(option["apCost"], 3+tier)
                self.assertEqual(option["targets"], [dict(targetId=expected, damage=0, **{effect:1+2*tier})])

    def test_duplicate_or_illegal_cast_keeps_ap(self):
        key = "enhancement_magic_1"
        skill = self.actor["battleSkillActions"][key]
        execute_skill(self.battle, self.actor, skill, self.actor, key)
        before = deepcopy(self.battle)
        for target in (self.actor, self.enemy):
            with self.assertRaises(ValueError):
                execute_skill(self.battle, self.actor, skill, target, key)
        self.assertEqual(self.battle, before)
        magic.end_turn(self.actor)
        self.assertEqual(self.actor[magic.BARRIER], 3)
        magic.end_turn(self.actor)
        self.assertNotIn(magic.BARRIER, self.actor)

    def test_hit_order_and_preview(self):
        self.actor[magic.WEAKNESS] = 3
        self.enemy[magic.BARRIER] = 5
        before = deepcopy(self.battle)
        options = basic_options(self.battle, self.actor, self.actor["position"])
        self.assertEqual(self.battle, before)
        self.assertEqual(strike(self.battle, self.actor, self.enemy), 2)
        self.assertNotIn(magic.WEAKNESS, self.actor)
        self.assertNotIn(magic.BARRIER, self.enemy)
        self.assertTrue(any(row.get("damage")==2 for group in options for row in group))

    def test_zero_and_absorbed_hits(self):
        self.actor[magic.WEAKNESS] = 3
        self.enemy[magic.BARRIER] = 3
        for damage in (0, 2):
            self.assertEqual(magic.reduced_damage(self.actor, self.enemy, damage, consume=True), 0)
        self.assertNotIn(magic.WEAKNESS, self.actor)
        self.assertEqual(self.enemy[magic.BARRIER], 3)

    def test_monster_cast_once(self):
        for species, effect in [("mist-frog", magic.WEAKNESS), ("moss-turtle", magic.BARRIER)]:
            battle = deepcopy(self.battle)
            player, enemy = battle["units"]
            equip_monster(enemy, species)
            automatic_turn(battle, enemy, [player])
            target = player if effect == magic.WEAKNESS else enemy
            self.assertEqual(target.pop(effect), 3)
            self.assertEqual(enemy["ap"], 3)
            enemy["ap"] = 7
            automatic_turn(battle, enemy, [player])
            self.assertEqual(len(enemy[magic.USED]), 1)
            self.assertNotIn(effect, target)

    def test_card_learns_level_zero_before_stat_check(self):
        for skill in magic.SKILLS.values():
            key = skill.replace("_", "-") + "-card"
            card = cards()[key]
            self.assertEqual(card["purchaseFacilityIds"], ["iseulon-bookshop"])
            data = dict(skills=dict(literacy=3), attributes=dict(intellect=1, spirit=1),
                        skillCards={key: dict(definitionSnapshot=card)})
            card_command(None, dict(data=data), SimpleNamespace(requestId=uuid4()), key, None, 0)
            self.assertEqual(data["skills"][skill], 0)
            self.assertEqual(set(next_skill_shortfalls(data, skill)), {"intellect", "spirit"})
            data["attributes"].update(intellect=2, spirit=2)
            self.assertFalse(next_skill_shortfalls(data, skill))

    def test_barrier_avoids_allies_whose_turn_is_imminent(self):
        partner = dict(self.enemy, id="partner", position=dict(column=1, row=2))
        self.battle["units"].append(partner)
        for actor in (self.enemy, partner):
            equip_monster(actor, "moss-turtle")
            choice, _ = decide(self.battle, actor, [self.actor])
            self.assertIs(choice[2], self.enemy)

    def test_manual_command_spends_once_and_shows_support(self):
        self.battle.update(id=str(uuid4()), participants=["hero"], status="ACTIVE")
        data = dict(hp=100)
        initial = self.actor["ap"]
        for key, target in [("enhancement_magic_1", self.actor), ("weakening_magic_1", self.enemy)]:
            action = Action(type="SKILL", battleId=self.battle["id"], turnId=1,
                            actionId=key, targetId=target["id"], endTurn=False)
            turn(self.battle, action, data)
            self.assertEqual(self.battle["spectatorActions"][-1]["presentation"]["motion"], "support")
        self.assertEqual(self.actor["ap"], initial - 8)
        self.assertEqual(strike(self.battle, self.enemy, self.actor), 4)
