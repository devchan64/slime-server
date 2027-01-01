"""승인된 캐릭터별 저장 사본을 묶어 대조한다. 운영 DB와 승인 원본은 변경하지 않는다."""
from copy import deepcopy
from dataclasses import dataclass

from app.application.knowledge_migration import MigrationPlan, plan_migration
from app.combat_stats import LOADOUT, SLOTS
from app.domain.battle_stats import EQUIPMENT
from app.domain.knowledge import MIGRATION
from app.domain.skill_loadout import LEARNED_ACTIONS
from app.learning_policy import LearningPolicy, fingerprint
from app.longsword_identifiers import BATTLE_ACTION_LOADOUT, BATTLE_SKILL_LOADOUT
from app.player_rest import BATTLE_ID
from app.postgres_game_observation import combat_points, observation_baselines
from app.postgres_game_progression import growth_quotes
from app.postgres_game_tactics import SKILL_ACTIONS, available_battle_actions, capture_tactics
from app.rule_errors import RuleError


def comparison(data: dict) -> dict:
    """진행 중인 전투를 건드리지 않고 다음 전투 사본과 실제 편성 순서를 대조한다."""
    unit = {EQUIPMENT: deepcopy(data.get(LOADOUT, {SLOTS: {}}))}
    capture_tactics(unit, data)
    return dict(
        growth=growth_quotes(data), scoutingScore=combat_points(data),
        scoutingBaselines=observation_baselines(data),
        available=list(available_battle_actions(data)),
        selected=data.get(BATTLE_ACTION_LOADOUT), legacySelection=data.get(BATTLE_SKILL_LOADOUT),
        actionOrder=list(unit[SKILL_ACTIONS]), battleHash=fingerprint(unit),
    )


@dataclass(frozen=True)
class Review:
    player_id: str
    version: int
    release_hash: str
    plan: MigrationPlan
    evidence: dict
    holds: tuple[str, ...]

    def report(self) -> dict:
        """복구용 원본과 영수증 본문은 보고서에 포함하지 않는다."""
        return dict(playerId=self.player_id, mappingVersion=self.version, policyHash=self.release_hash,
                    beforeHash=self.plan.before_hash, afterHash=self.plan.after_hash,
                    holds=list(self.holds), comparison=deepcopy(self.evidence),
                    rights=deepcopy(self.plan.candidate.get(LEARNED_ACTIONS, {})))

    def approval_key(self) -> str:
        return fingerprint(self.report())


def review_player(player_id: str, data: dict, policy: LearningPolicy) -> Review:
    if not policy.release_hash or not isinstance(player_id, str) or not player_id.strip():
        raise ValueError("발행 정책과 캐릭터 ID가 필요합니다.")
    plan = plan_migration(data, policy.lessons.knowledge, policy.mapping, policy.version,
                          release_hash=policy.release_hash)
    holds = list(plan.holds)
    if data.get(BATTLE_ID):
        holds.append("진행 중인 전투 종료 대기")
    evidence = {}
    if not holds:
        try:
            evidence = comparison(plan.original)
            if evidence != comparison(plan.candidate):
                holds.append("전투·성장·정찰 입력 변경")
        except (KeyError, TypeError, ValueError, RuleError) as error:
            holds.append(f"기존 저장 대조 실패 {type(error).__name__}")
    return Review(player_id, policy.version, policy.release_hash, plan, evidence, tuple(holds))


def stage_records(records: dict[str, dict], reviews: dict[str, Review], approvals: dict[str, str],
                  policy: LearningPolicy, *, restore: bool = False) -> dict[str, dict]:
    """승인 목록 전체를 확인한 뒤 새 사본을 반환한다. 복구에는 최초 전환 시의 검수본이 필요하다."""
    staged = deepcopy(records)
    for player_id, approval in approvals.items():
        review = reviews.get(player_id)
        if (not review or player_id not in records or review.player_id != player_id or review.holds
                or review.release_hash != policy.release_hash or review.version != policy.version
                or review.approval_key() != approval):
            raise ValueError(f"이관 승인 범위 또는 발행 정책 불일치 {player_id}")
        plan = review.plan
        if MIGRATION in plan.original:
            raise ValueError(f"최초 이관 검수본이 필요합니다. {player_id}")
        if fingerprint(plan.original) != plan.before_hash or fingerprint(plan.candidate) != plan.after_hash:
            raise ValueError(f"이관 사본 변경 {player_id}")
        if not restore:
            # 같은 정책 버전이라도 장비·정찰 원장 등 외부 판정 입력이 달라지면 재검수한다.
            refreshed = review_player(player_id, plan.original, policy)
            if refreshed.approval_key() != approval:
                raise ValueError(f"이관 대조 결과 변경 {player_id}")
        staged[player_id] = plan.restore(records[player_id]) if restore else plan.apply(records[player_id])
    return staged
