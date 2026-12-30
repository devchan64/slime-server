"""저장 슬롯 조회·저장·복구 심사 요청. 연결과 커밋은 호출자가 관리한다."""

import time

from psycopg.types.json import Jsonb

from app import rule_codes
from app.application.save_slots import SAVE_SCOPE_SQL, save_scope
from app.domain import story_regions, world_channels, world_season
from app.application.save_slots import capture_player_save_slot, lock_save_slot_owner
from app.rule_errors import require


def read_player_save_slots(connection, token):
    player_record = lock_save_slot_owner(connection, token)
    season_id = player_record["data"]["achievementSeasonId"]
    scope = Jsonb(save_scope(player_record["data"]))
    saved_slots = []
    for row in connection.execute(
        f"""SELECT slot,revision,saved_at,payload FROM game.player_save_slots
            WHERE owner_id=%s AND {SAVE_SCOPE_SQL}=%s ORDER BY slot""",
        (player_record["id"], scope),
    ):
        payload = row["payload"]
        require(
            payload.get("schemaVersion") == 2
            and isinstance(payload.get("equipment"), list)
            and all(isinstance(item, dict) and "definition_id" in item for item in payload["equipment"])
            and isinstance(payload.get("storage"), list),
            rule_codes.INVALID_SAVE,
            "지원하지 않는 저장본입니다.",
        )
        saved_player_data = payload["player"]
        summary = {
            key: saved_player_data.get(key)
            for key in (
                "name",
                "coins",
                "cp",
                "cpGeneral",
                "cpSeasonal",
                "sp",
                "attributes",
                "skills",
                "hp",
                "fp",
                "position",
                "lastMapId",
                "materials",
            )
        }
        saved_slots.append(
            dict(
                slot=row["slot"],
                revision=str(row["revision"]),
                savedAt=row["saved_at"],
                player=summary,
                equipment=[item["definition_id"] for item in payload["equipment"]],
                storedRewards=len(payload["storage"]),
            )
        )
    requests = connection.execute(
        f"""SELECT revision,slot,saved_at AS "savedAt",requested_at AS "requestedAt",status
            FROM game.player_restore_requests WHERE owner_id=%s AND {SAVE_SCOPE_SQL}=%s ORDER BY requested_at DESC LIMIT 30""",
        (player_record["id"], scope),
    ).fetchall()
    return dict(seasonId=season_id, slots=saved_slots, requests=requests)


def store_manual_save_slot(connection, slot_name, body, token):
    player_record = lock_save_slot_owner(connection, token)
    previous = connection.execute(
        f"""SELECT revision, {SAVE_SCOPE_SQL} AS scope, payload->'schemaVersion' AS version,
        payload->'player'->>'achievementSeasonId' AS season FROM game.player_save_slots
        WHERE owner_id=%s AND slot=%s FOR UPDATE""",
        (player_record["id"], slot_name),
    ).fetchone()
    require(
        not previous
        or (previous["version"] == 2 and previous["season"] == player_record["data"]["achievementSeasonId"]),
        rule_codes.SAVE_SLOT_CHANGED,
        "다른 시즌 또는 이전 형식의 저장본은 보존합니다.",
    )
    if previous and previous["scope"] != save_scope(player_record["data"]):
        # 전용 캐릭터의 이전 시즌 슬롯은 새 시즌 첫 저장으로 교체한다. 심사 사본은 그대로 보존한다.
        saved = previous["scope"]
        require(player_record["data"].get(story_regions.OPEN_WORLD)
                and saved[story_regions.OPEN_WORLD] is True
                and saved[world_channels.WORLD] == player_record["data"][world_channels.WORLD]
                and saved[world_channels.SEASON] and saved[world_season.START] and saved[world_season.VERSION],
                rule_codes.SAVE_SLOT_CHANGED, "현재 모드의 저장본을 확인하세요.")
        previous = None
    require(
        (previous["revision"] if previous else None) == body.expectedRevision,
        rule_codes.SAVE_SLOT_CHANGED,
        "저장 슬롯이 변경되었습니다. 새로고침 후 확인하세요.",
    )
    capture_player_save_slot(connection, player_record, slot_name, time.time())
    return dict(ok=True)


def request_player_save_review(connection, slot_name, body, token):
    player_record = lock_save_slot_owner(connection, token)
    scope = Jsonb(save_scope(player_record["data"]))
    existing = connection.execute(
        f"""SELECT 1 FROM game.player_restore_requests
        WHERE owner_id=%s AND slot=%s AND revision=%s AND payload->'schemaVersion'='2'::jsonb AND {SAVE_SCOPE_SQL}=%s""",
        (player_record["id"], slot_name, body.expectedRevision, scope),
    ).fetchone()
    if existing:
        return dict(ok=True)
    inserted = connection.execute(
        f"""INSERT INTO game.player_restore_requests(owner_id,slot,revision,saved_at,payload,requested_at)
        SELECT owner_id,slot,revision,saved_at,payload,%s FROM game.player_save_slots
        WHERE owner_id=%s AND slot=%s AND revision=%s AND payload->'schemaVersion'='2'::jsonb AND {SAVE_SCOPE_SQL}=%s RETURNING revision""",
        (time.time(), player_record["id"], slot_name, body.expectedRevision, scope),
    ).fetchone()
    require(inserted, rule_codes.SAVE_SLOT_CHANGED, "선택한 저장본이 없습니다. 새로고침 후 확인하세요.")
    return dict(ok=True)
