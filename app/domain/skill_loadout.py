"""스킬 해금, 액션 편성, 전투 시작 시점의 숙련 효과를 판정한다."""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum

from app.domain import common_actions, swordplay
from app.domain.battle_skills import (
    BATTLE_SKILL_EFFECTS, CONFIRMED_SKILL, EFFECT, REQUIRED_LEVEL,
    REQUIRES_FEEDING_ANATOMY, SKILL_ID, STATUS,
)

FEEDING_ANATOMY = "feedingAnatomy"
SKILL_INDEX = "skillIndex"
LOADOUT_LIMIT = "loadoutLimit"
LEARNED_ACTIONS = "learnedActions"


def unlocked_actions(
    definitions: Mapping[str, dict], levels: Mapping[str, int], *,
    feeding_anatomy: bool, learned: Mapping[str, dict] | None = None,
) -> dict[str, dict]:
    """전수 기록이 없는 구 저장만 자동 해금한다. 빈 기록은 기본 방어만 허용한다."""
    return {
        key: action for key, action in definitions.items()
        if action[STATUS] == CONFIRMED_SKILL
        and (learned is None or key == swordplay.BODY_GUARD or key in learned)
        and action[SKILL_ID] in levels
        and levels[action[SKILL_ID]] >= action[REQUIRED_LEVEL]
        and (action[EFFECT] in BATTLE_SKILL_EFFECTS or key in swordplay.FINISHERS)
        and (not action[REQUIRES_FEEDING_ANATOMY] or feeding_anatomy is True)
    }


class ActionSource(str, Enum):
    CARD = "card"
    LESSON = "lesson"
    BATTLE = "battle"
    INNATE = "innate"
    HABIT = "habit"
    TRANSMISSION = "transmission"
    LEGACY = "legacy"


SOURCE_KIND = "sourceKind"
SOURCE_ID = "sourceId"
RULE_VERSION = "ruleVersion"


def valid_receipt(receipt: dict) -> bool:
    """완료 근거가 없는 임의의 키를 습득 기록으로 해석하지 않는다."""
    if not isinstance(receipt, dict):
        return False
    source = receipt.get(SOURCE_ID)
    version = receipt.get(RULE_VERSION)
    return (
        receipt.get(SOURCE_KIND) in tuple(ActionSource)
        and isinstance(source, str) and bool(source.strip())
        and type(version) is int and version > 0
    )


def learned_actions(record: dict) -> Mapping[str, dict] | None:
    """명시한 전수 기록이 손상됐을 때 구형 자동 해금으로 돌아가지 않는다."""
    if LEARNED_ACTIONS not in record:
        return None
    learned = record[LEARNED_ACTIONS]
    if not isinstance(learned, dict) or any(
        not isinstance(key, str) or not key.strip() or not valid_receipt(receipt)
        for key, receipt in learned.items()
    ):
        raise ValueError("액션 전수 기록을 확인하세요.")
    return learned


@dataclass(frozen=True)
class ActionLoadout:
    """명시한 순서를 보존한다. 빈 튜플은 슬롯을 모두 해제한 편성이다."""

    action_ids: tuple[str, ...]

    def is_valid_for(self, unlocked: Mapping[str, dict], limit: int) -> bool:
        if len(set(self.action_ids)) != len(self.action_ids) or len(self.action_ids) > limit:
            return False
        return all(key != swordplay.BODY_GUARD and key in unlocked for key in self.action_ids)

    def matches_request(
        self, unlocked: Mapping[str, dict], limit: int, skill_ids: Sequence[str]
    ) -> bool:
        """편집 요청의 스킬 목록은 액션별 첫 등장 순서와 같아야 한다."""
        if not self.is_valid_for(unlocked, limit):
            return False
        owners = dict.fromkeys(unlocked[key][SKILL_ID] for key in self.action_ids)
        return tuple(owners) == tuple(skill_ids)


def battle_action_snapshot(
    unlocked: Mapping[str, dict],
    levels: Mapping[str, int],
    loadout: ActionLoadout | None,
    legacy_skills: Sequence[str],
) -> dict[str, dict]:
    """명시 편성이 없는 구 기록만 스킬 단위로 복원한다. AI 동률 판정을 위해 카탈로그 순서를 유지한다."""
    actions = {}
    for key, action in unlocked.items():
        skill = action[SKILL_ID]
        selected = skill in legacy_skills if loadout is None else key in loadout.action_ids
        if selected or key == swordplay.BODY_GUARD:
            actions[key] = swordplay.trained(action, levels[skill])
            # 구 전투는 저장 당시의 배율만 쓴다. 새 전투에서만 몸을 실어 얻는 최소 가산치를 고정한다.
            actions[key].update(common_actions.attack_modifiers(key))
    return actions
