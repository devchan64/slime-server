"""장비와 공방·길드 처리 결과 조회. 연결과 커밋은 호출자가 관리한다."""

from app import postgres_game_city as city
from app import postgres_game_workshop as workshop
from app import rule_codes
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.postgres_game_documents import permit_summary
from app.postgres_game_inventory import bag, display, owned
from app.rule_errors import require


def equipment(db, token, after, includeRefining):
    _, player, _ = lock_roster(db, token)
    rows = db.execute(
        """SELECT * FROM game.equipment_instances WHERE owner_player_id=%s
        AND retired_at IS NULL AND id>%s ORDER BY id LIMIT 51""",
        (player["id"], str(after) if after else ""),
    ).fetchall()
    slots = db.execute(
        """SELECT * FROM game.equipment_instances WHERE owner_player_id=%s
        AND retired_at IS NULL AND equipped_slot IS NOT NULL""",
        (player["id"],),
    )
    weight = db.execute(
        """SELECT coalesce(sum((definition_snapshot->>'weightG')::bigint),0) AS total
                          FROM game.equipment_instances WHERE owner_player_id=%s AND retired_at IS NULL""",
        (player["id"],),
    ).fetchone()["total"]
    from app.runtime_fields import runtime_fields

    now = database_time(db)
    permits = permit_summary(player, runtime_fields(), now)
    summary = bag(player["data"], includeRefining)
    summary["knownWeightG"] += weight
    summary["unknownWeightQuantity"] += len(permits["records"])
    return {
        "items": [display(r) for r in rows[:50]],
        "slots": {r["equipped_slot"]: display(r) for r in slots},
        "nextCursor": rows[49]["id"] if len(rows) > 50 else None,
        "serverTime": now,
        "travelerPermitSummary": permits,
        "playerVersion": player["data"].get("version"),
        "bag": summary,
        "knownEquipmentWeightG": weight,
    }


def equipment_history(db, instance_id, token):
    _, player, _ = lock_roster(db, token)
    item = owned(db, player["id"], instance_id)
    rows = db.execute(
        """SELECT event_kind AS "eventKind",state_version AS "stateVersion",created_at AS "createdAt"
        FROM game.equipment_history WHERE owner_player_id=%s AND instance_id=%s
        ORDER BY state_version DESC LIMIT 50""",
        (player["id"], item["id"]),
    ).fetchall()
    return {"instanceId": item["id"], "events": rows}


def refining_result(db, rid, token):
    _, player, _ = lock_roster(db, token)
    row = db.execute(
        """SELECT * FROM game.refining_contracts WHERE owner_player_id=%s
        AND request_id=%s AND facility_id<>%s""",
        (player["id"], str(rid), workshop.FACILITY),
    ).fetchone()
    require(row, rule_codes.WORKSHOP_RESULT_NOT_FOUND, "정제 계약을 찾을 수 없습니다.", 404)
    require(
        row["claimed_at"] is not None or city.verified_refining(db, row), workshop.REVIEW, workshop.GUIDANCE
    )
    return dict(city.receipt(row), requestId=str(rid), claimedAt=row["claimed_at"])


def city_result(db, rid, kind, token):
    _, player, _ = lock_roster(db, token)
    table = workshop.TABLES[kind]
    row = db.execute(
        f"""SELECT * FROM game.{table} WHERE owner_player_id=%s AND request_id=%s
        AND facility_id<>%s""",
        (player["id"], str(rid), workshop.FACILITY),
    ).fetchone()
    require(row, rule_codes.WORKSHOP_RESULT_NOT_FOUND, "공방 계약을 찾을 수 없습니다.", 404)
    q = row["quote"] if row["claimed_at"] is not None else workshop.verified_quote(db, row, kind)
    require(q, workshop.REVIEW, workshop.GUIDANCE)
    materials = q.get(
        "requiredMaterials", q.get("selectedMaterials", q.get("definitionSnapshot", {}).get("recipe", []))
    )
    return dict(
        requestId=str(rid),
        kind=kind,
        contractId=row["id"],
        facilityId=row["facility_id"],
        targetId=row.get("definition_id", row.get("instance_id")),
        expectedInstanceVersion=row.get("requested_version"),
        costP=q["costP"],
        materials=materials,
        batches=q.get("requestedBatches", []),
        quantity=q.get("quantity", 1),
        startedAt=row["started_at"],
        readyAt=row["ready_at"],
        claimedAt=row["claimed_at"],
    )


def guild_result(db, rid, token):
    _, player, _ = lock_roster(db, token)
    row = db.execute(
        "SELECT receipt FROM game.guild_material_sales WHERE owner_player_id=%s AND request_id=%s",
        (player["id"], str(rid)),
    ).fetchone()
    require(row, rule_codes.GUILD_SALE_NOT_FOUND, "판매 결과를 찾을 수 없습니다.", 404)
    return row["receipt"]
