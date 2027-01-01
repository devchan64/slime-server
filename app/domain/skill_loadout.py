"""스킬 해금, 액션 편성, 전투 시작 시점의 숙련 효과를 판정한다."""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.domain import swordplay
from app.domain.battle_skills import (
    BATTLE_SKILL_EFFECTS, CONFIRMED_SKILL, EFFECT, REQUIRED_LEVEL,
    REQUIRES_FEEDING_ANATOMY, SKILL_ID, STATUS,
)

FEEDING_ANATOMY = "feedingAnatomy"
SKILL_INDEX = "skillIndex"
LOADOUT_LIMIT = "loadoutLimit"


def unlocked_actions(
    definitions: Mapping[str, dict], levels: Mapping[str, int], *, feeding_anatomy: bool
) -> dict[str, dict]:
    """해금 조건만 검사한다. 무기 내구도와 AP 등 변하는 조건은 실행 시 검사한다."""
    return {
        key: action for key, action in definitions.items()
        if action[STATUS] == CONFIRMED_SKILL
        and action[SKILL_ID] in levels
        and levels[action[SKILL_ID]] >= action[REQUIRED_LEVEL]
        and (action[EFFECT] in BATTLE_SKILL_EFFECTS or key in swordplay.FINISHERS)
        and (not action[REQUIRES_FEEDING_ANATOMY] or feeding_anatomy is True)
    }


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
    return actions
