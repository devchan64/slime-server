"""파티 대여 해제와 영수증 검증. 연결과 커밋은 호출자가 관리한다."""

from psycopg.types.json import Jsonb

from app import rule_codes
from app.application.party import operation, public_receipt, save_player
from app.application.player_view import snapshot
from app.application.sessions import lock_roster
from app.application.world_access import require_season_action
from app.channel_jobs import database_time
from app.rule_errors import require
from app.domain import game_states


def remove(db, body, token, loan, request):
    session, player, _ = lock_roster(db, token)
    pid = player["id"]
    data = player["data"]
    require(not player["active"], rule_codes.INVALID_STATE, "기존 세션을 종료하세요.")
    prior = operation(db, pid, body.requestId)
    if prior:
        require(
            prior["request_body"] == request,
            rule_codes.IDEMPOTENCY_CONFLICT,
            "같은 요청 ID의 편성 내용이 다릅니다.",
        )
        receipt = public_receipt(prior["receipt"])
    else:
        require(
            data.get("mode") == game_states.PLAYER_FIELD and not data.get("battleId"),
            rule_codes.INVALID_STATE,
            "필드에서 편성을 변경하세요.",
        )
        require(
            data["version"] == body.expectedVersion, rule_codes.STATE_CHANGED, "파티 상태를 다시 확인하세요."
        )
        ids = data.get("borrowedPartyLoanIds", [])
        require(
            isinstance(ids, list)
            and all(isinstance(i, str) and i for i in ids)
            and len(set(ids)) == len(ids)
            and loan in ids,
            rule_codes.PARTY_CANDIDATE_UNAVAILABLE,
            "편성된 대여 파티원이 아닙니다.",
        )
        now = database_time(db)
        require_season_action(player, now)
        ids.remove(loan)
        data["lastUserActivityAt"] = now
        save_player(db, player)
        receipt = dict(
            requestId=str(body.requestId), loanId=loan, action="REMOVE", loanIds=ids, completedAt=now
        )
        db.execute(
            """INSERT INTO game.borrowed_formation_operations(owner_player_id,request_id,request_body,receipt)
            VALUES (%s,%s,%s,%s)""",
            (pid, str(body.requestId), Jsonb(request), Jsonb(receipt)),
        )
    return dict(receipt=receipt, state=snapshot(db, session, player))
