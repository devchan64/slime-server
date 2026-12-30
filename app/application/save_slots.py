"""저장 원본을 묶고 승인된 복구 자료만 잠근다. 복구 적용은 별도 작업이다."""

from uuid import uuid4

from psycopg.types.json import Jsonb

from app import rule_codes
from app.account_ownership import account_owner
from app.application.sessions import lock_roster
from app.application.reward_inbox import reward_scope
from app.longsword_identifiers import project_longsword_identifiers
from app.rule_errors import require


def capture_player_save_slot(connection, player_record, slot_name, saved_at):
    # 두 자산 집합은 같은 SQL 스냅샷에서 읽는다. 플레이어 행은 호출자가 잠갔다.
    related_assets = connection.execute(
        """
        SELECT (SELECT coalesce(jsonb_agg(to_jsonb(e) ORDER BY id),'[]') FROM game.equipment_instances e
                  WHERE owner_player_id=%s AND retired_at IS NULL) AS equipment,
               (SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY id),'[]') FROM game.account_rewards r
                  WHERE owner_id=%s AND reward_scope=%s AND status='STORED') AS storage
        """,
        (player_record["id"], account_owner(connection, player_record["id"]), Jsonb(reward_scope(player_record))),
    ).fetchone()
    stored_snapshot = dict(
        schemaVersion=2, player=player_record["data"], channel=player_record["channel"], **related_assets
    )
    connection.execute(
        """INSERT INTO game.player_save_slots(owner_id,slot,revision,saved_at,payload)
        VALUES (%s,%s,%s,%s,%s) ON CONFLICT(owner_id,slot) DO UPDATE SET
        revision=excluded.revision,saved_at=excluded.saved_at,payload=excluded.payload""",
        (
            player_record["id"],
            slot_name,
            uuid4(),
            saved_at,
            Jsonb(project_longsword_identifiers(stored_snapshot)),
        ),
    )


def lock_save_slot_owner(connection, token):
    _, player, _ = lock_roster(connection, token)
    require(not player["active"], rule_codes.PLAYER_BUSY, "기존 월드 세션 종료 후 이용하세요.")
    return player


def lock_approved_restore_payload(connection, owner_id, revision):
    """관리자 복구 트랜잭션의 입력만 검증한다. 재산 정산이나 적용 권한을 부여하지 않는다."""
    row = connection.execute(
        """
        SELECT request.payload FROM game.players AS owner
        JOIN game.player_restore_requests AS request ON request.owner_id=owner.id
        WHERE owner.id=%s AND request.revision=%s AND request.status='APPROVED'
          AND owner.data->>'achievementSeasonId'=request.payload->'player'->>'achievementSeasonId'
          AND request.payload->'schemaVersion'='2'::jsonb
        FOR UPDATE OF owner, request""",
        (owner_id, revision),
    ).fetchone()
    require(row, rule_codes.SAVE_SLOT_CHANGED, "현재 캐릭터의 승인된 복구 신청이 없습니다.")
    return project_longsword_identifiers(row["payload"])
