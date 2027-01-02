"""공개 원장의 시작 구성과 지식·액션·편성 계약을 함께 대조한다."""
from copy import deepcopy
from unittest import TestCase

from app.application import world_entry
from app.domain.learning_policy import card_editions
from app.domain.story_regions import GARAM
from app.learning_policy import published_policy
from app.monster_profiles import profiles
from app.monster_knowledge import validate_reserve_profiles
from app.game_ledger import load_game_ledger


class PublishedKnowledgeTests(TestCase):
    def test_knowledge_and_action_minimums_are_separate(self):
        policy = published_policy()
        rules = policy.lessons.knowledge
        self.assertEqual(len(rules.rules), 32)
        self.assertEqual(len(policy.drills), 29)
        self.assertEqual(len(policy.studies), 5)
        self.assertEqual(len(policy.exercises), 8)
        self.assertEqual(rules.requirements("commerce", 4), dict(intellect=2, speaking=2, literacy=1))
        self.assertEqual(rules.requirements("phase_studies", 0), dict(thermal_studies=2, material_studies=1))
        self.assertEqual(rules.requirements("growth_studies", 0), dict(vital_studies=2, material_studies=1))
        self.assertEqual(rules.requirements("dream_studies", 0), dict(memory_studies=2, resonance_studies=2))
        self.assertNotIn("spirit", rules.requirements("material_studies", 7))
        self.assertEqual(dict(policy.lessons.rules["enhancement_magic_3"].attributes)["spirit"], 4)

    def test_approved_start_and_card_keys(self):
        player = world_entry.starting_data("sample", "sample", world_entry.initial(), 0,
                                           story_pending=False, learning_scope=GARAM)
        self.assertEqual(player["knowledgeLevels"], {"physical_activity": 1, "literacy": 1})
        self.assertEqual(player["learnedActions"], {})
        self.assertEqual(card_editions({"sample": {"1": "cut"}}), {"sample": {1: "cut"}})
        for versions in ({"01": "cut"}, {"1": "cut", 1: "cut"}, {True: "cut"}):
            with self.assertRaises(ValueError):
                card_editions({"sample": versions})

    def test_reserve_is_validated_without_entering_encounters(self):
        document = load_game_ledger()["config.knowledge.index"]
        active, variants, _ = profiles()
        reserve = document["reserveProfiles"]
        self.assertEqual((len(active), len(variants), len(reserve)), (30, 5, 10))
        self.assertEqual(sum(len(p["battleActionLoadout"]) for p in (active | variants).values()), 61)
        self.assertEqual(sum(len(p["actionSources"]) for p in reserve.values()), 16)
        self.assertEqual(active["moss-turtle"]["knowledgeLevels"]["material_studies"], 1)
        invalid = deepcopy(reserve)
        del invalid["뿌리 봉합꾼"]["knowledgeLevels"]["vital_studies"]
        with self.assertRaises(ValueError):
            validate_reserve_profiles(invalid, published_policy())

    def test_reach_all_subjects_without_automatic_action_grants(self):
        from app.item_catalog import cards
        from app.learning_policy import grant_skill
        from app.postgres_game_progression import grow_skill, study_choices, study_knowledge
        from app.rule_errors import RuleError

        policy = published_policy()
        player = world_entry.starting_data("sample", "sample", world_entry.initial(), 0,
                                           story_pending=False, learning_scope=GARAM)
        player.update(mode="FIELD", attributes=dict(body=20, intellect=20, spirit=20), sp=100000)
        grant_skill(player, "speaking", 1)
        lessons = policy.entry_lessons | policy.studies
        mapped = {owner: key for key, owner in policy.mapping.items()}
        card_skills = {card["grantsSkill"] for card in cards().values()}
        self.assertEqual(len(lessons), 15)
        self.assertEqual(len(study_choices(player)), 15)
        before = deepcopy(player)
        for subject, place in (("defense_technique", "wrong"), ("seongmunjigi", "iseulon-bookshop")):
            with self.assertRaises(RuleError):
                study_knowledge(player, subject, 0, place)
            self.assertEqual(player, before)
        # 입문할 수 있는 과목을 먼저 성장시킨 뒤 다음 순회에서 심화 과목을 연다.
        pending = set(policy.lessons.knowledge.rules)
        while pending:
            previous = pending.copy()
            for key in sorted(previous):
                if policy.lessons.knowledge.shortfalls(key, 8, player["attributes"], player["knowledgeLevels"]):
                    continue
                if key in lessons:
                    study_knowledge(player, key, 0, lessons[key]["facilityId"])
                elif key not in player["knowledgeLevels"]:
                    self.assertIn(mapped[key], card_skills)
                    grant_skill(player, mapped[key], 0)
                for target in range(player["knowledgeLevels"][key] + 1, 9):
                    if key in mapped:
                        grow_skill(player, mapped[key])
                    else:
                        study_knowledge(player, key, target, None)
                pending.remove(key)
            self.assertNotEqual(previous, pending)
        self.assertEqual(len(study_choices(player)), 5)
        self.assertEqual(player["knowledgeLevels"], dict.fromkeys(policy.lessons.knowledge.rules, 8))
        self.assertEqual(player["learnedActions"], {})

    def test_each_card_opens_one_subject_and_preserves_its_growth_path(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from app.item_catalog import cards
        from app.postgres_game_economy import bookshop, card_command, card_info, facilities
        from app.postgres_game_progression import study_choices
        from app.rule_errors import RuleError

        policy = published_policy()
        subjects = set()
        for card, spec in cards().items():
            with self.subTest(card=card):
                skill = spec["grantsSkill"]
                subject = policy.mapping.get(skill, skill)
                subjects.add(subject)
                data = world_entry.starting_data("sample", "sample", world_entry.initial(), 0,
                                                 story_pending=False, learning_scope=GARAM)
                # 각 카드 외의 선행 과목은 이미 성장한 캐릭터로 구매부터 사용까지 확인한다.
                levels = {key: 8 for key in policy.lessons.knowledge.rules if key != subject}
                skills = {key: levels[owner] for key, owner in policy.mapping.items() if owner in levels}
                facility = spec.get("purchaseFacilityIds", ["iseulon-bookshop"])[0]
                city = facilities()[facility]["cityId"]
                data.update(knowledgeLevels=levels, knowledgeGrowthBaselines=levels.copy(),
                            skills=skills, skillGrowthBaselines=skills.copy(), coins=1000,
                            attributes=dict(body=20, intellect=20, spirit=20),
                            citizenships=[dict(playerId="sample", cityId=city, source="initial", startsAt=0, expiresAt=10)])
                player = dict(id="sample", data=data)
                with patch("app.postgres_game_economy.city_rate", return_value=10000):
                    entry = next(row for row in bookshop(None, player, facility, 1) if row["cardId"] == card)
                    purchase = SimpleNamespace(requestId="buy", definitionVersion=entry["definitionVersion"],
                                               priceP=entry["priceP"])
                    card_command(None, player, purchase, card, facility, 1)
                self.assertEqual(data["coins"], 1000 - spec["basePriceP"])
                use = SimpleNamespace(requestId="read")
                if subject == "dream_studies":
                    data["knowledgeLevels"].pop("memory_studies")
                    with self.assertRaises(RuleError):
                        card_command(None, player, use, card, None, 2)
                    self.assertIn(card, data["skillCards"])
                    data["knowledgeLevels"]["memory_studies"] = 8
                card_command(None, player, use, card, None, 2)
                self.assertNotIn(card, data["skillCards"])
                self.assertTrue(card_info(data, card, spec)["learned"])
                self.assertEqual(data["knowledgeLevels"][subject], 0)
                self.assertEqual(data["knowledgeGrowthBaselines"][subject], 0)
                if subject in policy.studies:
                    self.assertNotIn(skill, data["skills"])
                    choice = next(row for row in study_choices(data) if row["knowledgeId"] == subject)
                    self.assertEqual(choice["targetLevel"], 1)
                else:
                    self.assertEqual(data["skills"][skill], 0)
        self.assertEqual(subjects, set(policy.lessons.knowledge.rules))
