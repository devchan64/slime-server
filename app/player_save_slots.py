"""본인 플레이어의 세이브 슬롯과 복구 신청. 신청 시 검토할 사본을 고정한다."""
import time
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from psycopg.types.json import Jsonb
from app.account_ownership import account_owner

from app.db import connect
from app.longsword_identifiers import project_longsword_identifiers
from app.postgres_game_players import access_token, lock_roster
from app.rule_errors import require

PLAYER_SAVE_ROUTER = APIRouter(prefix='/v1/game/save-slots')
PLAYER_SAVE_V2_ROUTER = APIRouter(prefix='/v2/players/me/save-slots')
ManualSlotName = Literal['manual1', 'manual2']
PlayerSlotName = Literal['auto', 'manual1', 'manual2']


class ExpectedSaveRevision(BaseModel):
    expectedRevision: UUID | None


def capture_player_save_slot(connection, player_record, slot_name, saved_at):
    # 두 자산 집합은 같은 SQL 스냅샷에서 읽는다. 플레이어 행은 호출자가 잠갔다.
    related_assets = connection.execute("""
        SELECT (SELECT coalesce(jsonb_agg(to_jsonb(e) ORDER BY id),'[]') FROM game.equipment_instances e
                  WHERE owner_player_id=%s AND retired_at IS NULL) AS equipment,
               (SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY id),'[]') FROM game.account_rewards r
                  WHERE owner_id=%s AND status='STORED') AS storage
        """, (player_record['id'], account_owner(connection, player_record['id']))).fetchone()
    stored_snapshot = dict(schemaVersion=2, player=player_record['data'], channel=player_record['channel'], **related_assets)
    connection.execute("""INSERT INTO game.player_save_slots(owner_id,slot,revision,saved_at,payload)
        VALUES (%s,%s,%s,%s,%s) ON CONFLICT(owner_id,slot) DO UPDATE SET
        revision=excluded.revision,saved_at=excluded.saved_at,payload=excluded.payload""",
        (player_record['id'], slot_name, uuid4(), saved_at, Jsonb(project_longsword_identifiers(stored_snapshot))))


def lock_save_slot_owner(connection, token):
    _, player, _ = lock_roster(connection, token)
    require(not player["active"], "PLAYER_BUSY", "기존 월드 세션 종료 후 이용하세요.")
    return player


def lock_approved_restore_payload(connection, owner_id, revision):
    """관리자 복구 트랜잭션의 입력만 검증한다. 재산 정산이나 적용 권한을 부여하지 않는다."""
    row = connection.execute("""
        SELECT request.payload FROM game.players AS owner
        JOIN game.player_restore_requests AS request ON request.owner_id=owner.id
        WHERE owner.id=%s AND request.revision=%s AND request.status='APPROVED'
          AND owner.data->>'achievementSeasonId'=request.payload->'player'->>'achievementSeasonId'
          AND request.payload->'schemaVersion'='2'::jsonb
        FOR UPDATE OF owner, request""", (owner_id, revision)).fetchone()
    require(row, 'SAVE_SLOT_CHANGED', '현재 캐릭터의 승인된 복구 신청이 없습니다.')
    return project_longsword_identifiers(row['payload'])


@PLAYER_SAVE_ROUTER.get('')
@PLAYER_SAVE_V2_ROUTER.get('')
def read_player_save_slots(token=Depends(access_token)):
    with connect() as connection:
        player_record = lock_save_slot_owner(connection, token)
        season_id = player_record['data']['achievementSeasonId']
        saved_slots = []
        for row in connection.execute("""SELECT slot,revision,saved_at,payload FROM game.player_save_slots
                WHERE owner_id=%s AND payload->'player'->>'achievementSeasonId'=%s ORDER BY slot""",(player_record['id'],season_id)):
            payload = row['payload']
            require(payload.get('schemaVersion') == 2 and isinstance(payload.get('equipment'), list)
                    and all(isinstance(item, dict) and 'definition_id' in item for item in payload['equipment'])
                    and isinstance(payload.get('storage'), list), 'INVALID_SAVE', '지원하지 않는 저장본입니다.')
            saved_player_data = payload['player']
            summary = {key:saved_player_data.get(key) for key in (
                'name','coins','cp','cpGeneral','cpSeasonal','sp','attributes','skills','hp','fp','position','lastMapId','materials')}
            saved_slots.append(dict(slot=row['slot'],revision=str(row['revision']),savedAt=row['saved_at'],
                player=summary,equipment=[item['definition_id'] for item in payload['equipment']],
                storedRewards=len(payload['storage'])))
        requests = connection.execute("""SELECT revision,slot,saved_at AS "savedAt",requested_at AS "requestedAt",status
                FROM game.player_restore_requests WHERE owner_id=%s AND payload->'player'->>'achievementSeasonId'=%s ORDER BY requested_at DESC LIMIT 30""",(player_record['id'],season_id)).fetchall()
        return dict(seasonId=season_id,slots=saved_slots,requests=requests)


@PLAYER_SAVE_V2_ROUTER.put('/{slot_name}')
@PLAYER_SAVE_ROUTER.put('/{slot_name}')
def store_manual_save_slot(slot_name: ManualSlotName, body: ExpectedSaveRevision, token=Depends(access_token)):
    with connect() as connection:
        player_record = lock_save_slot_owner(connection, token)
        previous = connection.execute("""SELECT revision, payload->'schemaVersion' AS version,
            payload->'player'->>'achievementSeasonId' AS season FROM game.player_save_slots
            WHERE owner_id=%s AND slot=%s FOR UPDATE""", (player_record['id'], slot_name)).fetchone()
        require(not previous or (previous['version'] == 2 and
                previous['season'] == player_record['data']['achievementSeasonId']),
                'SAVE_SLOT_CHANGED', '다른 시즌 또는 이전 형식의 저장본은 보존합니다.')
        require((previous['revision'] if previous else None)==body.expectedRevision,
                'SAVE_SLOT_CHANGED','저장 슬롯이 변경되었습니다. 새로고침 후 확인하세요.')
        capture_player_save_slot(connection,player_record,slot_name,time.time())
        return dict(ok=True)


@PLAYER_SAVE_V2_ROUTER.post('/{slot_name}/restore-requests')
@PLAYER_SAVE_ROUTER.post('/{slot_name}/restore-requests')
def request_player_save_review(slot_name: PlayerSlotName, body: ExpectedSaveRevision, token=Depends(access_token)):
    with connect() as connection:
        player_record = lock_save_slot_owner(connection, token)
        season_id = player_record['data']['achievementSeasonId']
        existing = connection.execute("""SELECT 1 FROM game.player_restore_requests
            WHERE owner_id=%s AND slot=%s AND revision=%s AND payload->'schemaVersion'='2'::jsonb AND payload->'player'->>'achievementSeasonId'=%s""",(player_record['id'],slot_name,body.expectedRevision,season_id)).fetchone()
        if existing:
            return dict(ok=True)
        inserted = connection.execute("""INSERT INTO game.player_restore_requests(owner_id,slot,revision,saved_at,payload,requested_at)
            SELECT owner_id,slot,revision,saved_at,payload,%s FROM game.player_save_slots
            WHERE owner_id=%s AND slot=%s AND revision=%s AND payload->'schemaVersion'='2'::jsonb AND payload->'player'->>'achievementSeasonId'=%s RETURNING revision""",
            (time.time(),player_record['id'],slot_name,body.expectedRevision,season_id)).fetchone()
        require(inserted,'SAVE_SLOT_CHANGED','선택한 저장본이 없습니다. 새로고침 후 확인하세요.')
        return dict(ok=True)
