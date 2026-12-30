"""마감 전에 접수한 공방 계약을 잠긴 이전 시즌 캐릭터의 소유 목록에 한 번만 반영한다."""
from app import postgres_game_city as city, postgres_game_workshop as workshop, rule_codes
from app.domain.player import DATA, advance_version
from app.repositories import world_seasons
from app.repositories.players import save_progress
from app.rule_errors import require

STARTED = "started_at"
READY = "ready_at"
FACILITY = "facility_id"
CONTRACT = "id"


def settle_workshop_contracts(db, player, source, now):
    """시즌 지급 트랜잭션 안에서만 호출한다. 예정 시각 전 또는 원본 불일치 시 지급 전체를 보류한다."""
    pid = player["id"]
    pending = []
    for kind, table in workshop.TABLES.items():
        rows = db.execute(f"""SELECT * FROM game.{table}
            WHERE owner_player_id=%s AND claimed_at IS NULL ORDER BY id FOR UPDATE NOWAIT""", (pid,)).fetchall()
        for row in rows:
            require(source[world_seasons.START] <= row[STARTED] < source[world_seasons.END],
                    workshop.REVIEW, workshop.GUIDANCE)
            require(row[READY] <= now, rule_codes.WORLD_WORKSHOP_PENDING, "공방 작업 완료를 기다려 주세요.")
            pending.append((kind, row))
    if not pending:
        return
    for kind, row in pending:
        facility, cid = row[FACILITY], row[CONTRACT]
        if kind == workshop.REFINING and facility != workshop.FACILITY:
            city.claim_refining(db, player, facility, cid, now)
        else:
            command = workshop.unclaimed_order(db, row)
            quote = workshop.verified_quote(db, row, kind)
            require(command and quote and workshop.order_matches(row, quote, command),
                    workshop.REVIEW, workshop.GUIDANCE)
            workshop.claim(db, player, kind, cid, now, facility)
    advance_version(player[DATA])
    save_progress(db, pid, player[DATA])
