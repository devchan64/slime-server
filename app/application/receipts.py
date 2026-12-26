"""기존 명령의 직렬화와 응답 정책은 호출부에서 결정한다."""

from app import rule_codes
from app.repositories import commands
from app.rule_errors import require

HASH = "hash"
RESULT = "result"
KIND = "kind"


def previous_command(
    db,
    player_id,
    request_id,
    digest,
    *,
    kind=None,
    include_hunt=False,
    code=rule_codes.IDEMPOTENCY_CONFLICT,
    message="다른 명령에 사용한 요청 ID입니다.",
):
    """버전 확인 전에 비교한다. 일치하면 호출자가 원래 응답 또는 최신 상태를 반환한다."""
    prior = commands.find(db, player_id, request_id, include_hunt=include_hunt)
    if prior is None:
        return None
    require(prior[HASH] == digest, code, message)
    if kind is not None:
        require(prior[RESULT].get(KIND) == kind, code, message)
    return prior


def previous_social_command(db, player_id, request_id, fingerprint):
    return previous_command(
        db,
        player_id,
        request_id,
        fingerprint,
        code=rule_codes.REQUEST_CONFLICT,
        message="이미 사용한 요청입니다.",
    )
