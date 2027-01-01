"""전환 사본과 복구 계획만 만든다. 운영 저장과 적용 승인은 호출자 경계에 둔다."""
from copy import deepcopy
from dataclasses import dataclass

from app.domain.knowledge import BASELINES, KNOWLEDGE, MIGRATION, KnowledgeCatalog
from app.domain.player_precision import ATTRIBUTES, PLAYER_ATTRIBUTE_FIELD_NAMES
from app.domain.skill_growth import INCLUDES, SKILLS
from app.domain.skill_loadout import (
    ActionLoadout, ActionSource, LEARNED_ACTIONS, LOADOUT_LIMIT, SKILL_INDEX, learned_actions,
)
from app.domain.swordplay import BODY_GUARD, current_slots
from app.longsword_identifiers import BATTLE_ACTION_LOADOUT
from app.postgres_game_inventory import catalog
from app.postgres_game_observation import rules as observation_rules
from app.learning_policy import FORMAT_VERSION, PREVIOUS_HASH, POLICY_HASH, MAPPING_HASH, MAPPING_VERSION, SKILL_BASELINES, fingerprint
from app.postgres_game_tactics import available_battle_actions

VERSION = "version"


@dataclass(frozen=True)
class MigrationPlan:
    original: dict
    candidate: dict
    before_hash: str
    after_hash: str
    holds: tuple[str, ...]

    def apply(self, current: dict) -> dict:
        """계획 이후 카드 소비나 성장 등 별도 거래가 발생한 경우 덮어쓰지 않는다."""
        if self.holds or fingerprint(self.candidate) != self.after_hash:
            raise ValueError("보류 또는 변경된 이관 계획입니다.")
        if fingerprint(current) not in (self.before_hash, self.after_hash):
            raise ValueError("이관 대상 상태가 달라졌습니다.")
        return deepcopy(self.candidate)

    def restore(self, current: dict) -> dict:
        """거래가 추가된 기록은 자동 역변환할 수 없다."""
        if fingerprint(self.original) != self.before_hash:
            raise ValueError("복구 원본이 변경됐습니다.")
        if fingerprint(current) not in (self.after_hash, self.before_hash):
            raise ValueError("후속 거래를 대조한 뒤 복구하세요.")
        return deepcopy(self.original)


def _project_levels(data: dict, candidate: KnowledgeCatalog, mapping: dict[str, str],
                    issues: list[str]) -> tuple[dict, dict]:
    skills = data[SKILLS]
    baselines = data.get(SKILL_BASELINES, {})
    registered = catalog()[SKILL_INDEX][INCLUDES][SKILLS]
    initial = observation_rules()[3]
    levels = {}
    projected = {}
    for source, value in skills.items():
        target = mapping.get(source)
        if source not in registered or target not in candidate.rules or target in levels:
            issues.append(f"미승인·중복 대응 {source}")
            continue
        baseline = baselines.get(source, 1)
        if type(value) is not int or type(baseline) is not int or not 0 <= baseline <= value:
            issues.append(f"성장 기준선 확인 필요 {source}")
            continue
        if source not in baselines and initial.get(source, 1) != baseline:
            issues.append(f"정찰 기준선 불일치 {source}")
        levels[target] = value
        projected[target] = baseline
    for key, value in levels.items():
        missing = candidate.shortfalls(key, value, data[ATTRIBUTES], levels)
        if missing:
            issues.append(f"선행 미달 {key} {missing}")
    return levels, projected


def plan_migration(data: dict, candidate: KnowledgeCatalog, approved: dict[str, str],
                   mapping_version: int, *, release_hash: str | None = None) -> MigrationPlan:
    """승인 목록 밖의 스킬이 하나라도 있으면 전체 기록을 그대로 보존한다."""
    if type(mapping_version) is not int or mapping_version < 1:
        raise ValueError("이관 대응 버전이 필요합니다.")
    before = deepcopy(data)
    digest = fingerprint(before)
    issues = []
    mapping_hash = fingerprint(approved)
    if len(set(approved.values())) != len(approved) or not set(approved.values()) <= candidate.rules.keys():
        return MigrationPlan(before, deepcopy(before), digest, digest, ("지식 대응표 중복 또는 미등록",))
    if MIGRATION in before:
        marker = before[MIGRATION]
        if (not isinstance(marker, dict) or marker.get(VERSION) != FORMAT_VERSION
                or marker.get(MAPPING_VERSION) != mapping_version
                or marker.get(POLICY_HASH) != release_hash
                or marker.get(MAPPING_HASH) != mapping_hash or not marker.get(PREVIOUS_HASH)
                or not all(isinstance(before.get(k), dict) for k in (KNOWLEDGE, BASELINES, LEARNED_ACTIONS))):
            issues.append("이관 버전 또는 저장 형식 불일치")
        else:
            try:
                learned_actions(before)
            except ValueError:
                issues.append("기존 액션 전수 기록 손상")
            levels = before[KNOWLEDGE]
            bases = before[BASELINES]
            if levels.keys() != bases.keys() or not levels.keys() <= candidate.rules.keys() or any(
                type(n) is not int or type(bases[k]) is not int or not 0 <= bases[k] <= n
                for k, n in levels.items()
            ):
                issues.append("이관된 지식 또는 기준선 확인 필요")
            elif (not isinstance(before.get(SKILLS), dict) or not isinstance(before.get(ATTRIBUTES), dict)
                  or not isinstance(before.get(SKILL_BASELINES, {}), dict)
                  or any(type(before[ATTRIBUTES].get(k)) is not int or before[ATTRIBUTES][k] < 1
                         for k in PLAYER_ATTRIBUTE_FIELD_NAMES)):
                issues.append("이관된 보유 상태 확인 필요")
            else:
                for source, level in before[SKILLS].items():
                    target = approved.get(source)
                    baseline = before.get(SKILL_BASELINES, {}).get(source, 1)
                    if (type(level) is not int or type(baseline) is not int or target not in levels
                            or level != levels[target] or baseline != bases[target]):
                        issues.append(f"이관된 성장 기록 불일치 {source}")
                for source, target in approved.items():
                    if target in levels and source not in before[SKILLS]:
                        issues.append(f"기존 숙련 기록 누락 {source}")
                for key, level in levels.items():
                    missing = candidate.shortfalls(key, level, before[ATTRIBUTES], levels)
                    if missing:
                        issues.append(f"선행 미달 {key} {missing}")
        return MigrationPlan(before, deepcopy(before), digest, digest, tuple(issues))
    if any(field in before for field in (KNOWLEDGE, BASELINES, LEARNED_ACTIONS)):
        issues.append("이관 근거 없는 기존 권리")
    if not all(isinstance(before.get(key), dict) for key in (SKILLS, ATTRIBUTES)) or not isinstance(
        before.get(SKILL_BASELINES, {}), dict
    ):
        issues.append("보유 상태 확인 필요")
    if issues:
        return MigrationPlan(before, deepcopy(before), digest, digest, tuple(issues))

    if any(type(before[ATTRIBUTES].get(field)) is not int or before[ATTRIBUTES][field] < 1
           for field in PLAYER_ATTRIBUTE_FIELD_NAMES):
        issues.append("능력치 기록 확인 필요")
        return MigrationPlan(before, deepcopy(before), digest, digest, tuple(issues))
    levels, baselines = _project_levels(before, candidate, approved, issues)
    if issues:
        return MigrationPlan(before, deepcopy(before), digest, digest, tuple(issues))
    unlocked = available_battle_actions(before)
    if BATTLE_ACTION_LOADOUT in before:
        selected = before[BATTLE_ACTION_LOADOUT]
        if (not isinstance(selected, list) or not all(isinstance(key, str) for key in selected)
                or len(set(selected)) != len(selected)):
            issues.append("편성 저장 형식 확인 필요")
        elif not ActionLoadout(tuple(current_slots(selected))).is_valid_for(
            unlocked, catalog()[SKILL_INDEX][LOADOUT_LIMIT]
        ):
            issues.append("미등록 또는 사용할 수 없는 편성")
    if issues:
        return MigrationPlan(before, deepcopy(before), digest, digest, tuple(issues))

    result = deepcopy(before)
    result[KNOWLEDGE] = levels
    result[BASELINES] = baselines
    result[LEARNED_ACTIONS] = {
        key: dict(sourceKind=ActionSource.LEGACY.value, sourceId=key, ruleVersion=mapping_version)
        for key in unlocked if key != BODY_GUARD
    }
    result[MIGRATION] = {
        VERSION: FORMAT_VERSION, MAPPING_VERSION: mapping_version,
        MAPPING_HASH: mapping_hash, PREVIOUS_HASH: digest,
    }
    if release_hash is not None:
        result[MIGRATION][POLICY_HASH] = release_hash
    if available_battle_actions(result) != unlocked:
        raise ValueError("기존 액션 권리가 변경됐습니다.")
    return MigrationPlan(before, result, digest, fingerprint(result), ())
