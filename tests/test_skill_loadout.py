"""공개 검술 동작으로 해금, 편성 편집, 전투 사본의 경계를 확인한다."""
from unittest import TestCase

from app.domain import swordplay as sword
from app.domain.battle_skills import REQUIRES_FEEDING_ANATOMY
from app.domain.battle_stats import LONGSWORD_TECHNIQUE, PHYSICAL_ACTIVITY, POWER
from app.domain.skill_loadout import ActionLoadout, battle_action_snapshot, unlocked_actions


class SkillLoadoutTests(TestCase):
    def setUp(self):
        self.levels = {LONGSWORD_TECHNIQUE: 3, PHYSICAL_ACTIVITY: 1}
        self.actions = unlocked_actions(sword.TECHNIQUES, self.levels, feeding_anatomy=False)

    def test_unlock_checks_level_and_anatomy(self):
        self.assertIn(sword.WIND_PATH, self.actions)
        self.assertNotIn(sword.RETURN_WIND, self.actions)
        definitions = {sword.CUT: {**sword.TECHNIQUES[sword.CUT], REQUIRES_FEEDING_ANATOMY: True}}
        self.assertFalse(unlocked_actions(definitions, self.levels, feeding_anatomy=False))
        self.assertTrue(unlocked_actions(definitions, self.levels, feeding_anatomy=True))
        self.assertFalse(unlocked_actions(definitions, {}, feeding_anatomy=True))

    def test_reject_invalid_edits(self):
        for ids in ((sword.BODY_GUARD,), (sword.CUT, sword.CUT), (sword.RETURN_WIND,), ("unknown",)):
            with self.subTest(ids=ids):
                self.assertFalse(ActionLoadout(ids).is_valid_for(self.actions, 2))
        slots = ActionLoadout((sword.WIND_PATH, sword.CUT))
        self.assertFalse(slots.is_valid_for(self.actions, 1))
        self.assertFalse(slots.matches_request(self.actions, 2, [PHYSICAL_ACTIVITY]))
        self.assertTrue(slots.matches_request(self.actions, 2, [LONGSWORD_TECHNIQUE]))

    def test_empty_slots_disable_legacy_skills_but_keep_free_guard(self):
        legacy = [LONGSWORD_TECHNIQUE]
        old = battle_action_snapshot(self.actions, self.levels, None, legacy)
        empty = battle_action_snapshot(self.actions, self.levels, ActionLoadout(()), legacy)
        self.assertIn(sword.CUT, old)
        self.assertEqual(list(empty), [sword.BODY_GUARD])

    def test_snapshot_preserves_catalog_order_without_equipping_other_unlocks(self):
        slots = ActionLoadout((sword.WIND_PATH, sword.CUT))
        snapshot = battle_action_snapshot(self.actions, self.levels, slots, [])
        self.assertEqual(list(snapshot), [sword.CUT, sword.BODY_GUARD, sword.WIND_PATH])
        self.assertEqual(slots.action_ids, (sword.WIND_PATH, sword.CUT))
        power = self.actions[sword.CUT][POWER]
        snapshot[sword.CUT][POWER] = 0
        self.assertEqual(self.actions[sword.CUT][POWER], power)
