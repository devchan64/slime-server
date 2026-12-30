"""샘플 공방과 도시 공방의 공통 계약 저장 및 수령."""
from app.domain import item_codes
from app.workshop_quotes import (
    FORMAT as FORMAT,
    CITY_FORMAT as CITY_FORMAT,
    REPAIR as REPAIR,
    REFINING as REFINING,
    CRAFT as CRAFT,
    quote as quote,
    quote_token as quote_token,
    public_quote as public_quote,
)
from app.domain.rewards import COINS, pay_cost
from app import rule_codes

from uuid import uuid4

from psycopg.types.json import Jsonb

from app.postgres_game_inventory import change, debit, history, owned
from app.rule_errors import require
from app.production_catalog import PRODUCTION_RESULT, crafted_equipment_level

from app.workshop_quotes import FACILITY as FACILITY, FORMAT_KEY as FORMAT_KEY
ORDER = "order"
CITY_ORDER = "city_order"
REFINE = "refine"
CLAIM_PREFIX = "claim:"
REVIEW = "CONTRACT_REVIEW_REQUIRED"
GUIDANCE = "계약과 주문 기록을 확인할 수 없습니다. 계약 번호로 관리자에게 정산 검토를 요청하세요."
TABLES = {
    REFINING: "refining_contracts",
    "material": "material_craft_contracts",
    CRAFT: "equipment_craft_contracts",
    "consumable": "consumable_craft_contracts",
    REPAIR: "equipment_repair_contracts",
}


def create(db, player, body, now, facility=FACILITY):
    pid, data = player["id"], player["data"]
    if facility != FACILITY:
        from app.postgres_game_production import quote as production_quote
        q, token = production_quote(db, player, facility, body.kind, body.targetId, body.quantity,
                                    body.materialInputs, body.batchInputs)
        require(body.expectedInstanceVersion == q.get("instanceVersion"), rule_codes.STATE_CHANGED, "장비 버전을 확인하세요.")
    elif hasattr(body, "collectionId"):
        q, token = quote(db, pid, "refining", body.collectionId, body.quantity, body.grade)
    else:
        q, token = quote(db, pid, body.kind, body.targetId, body.quantity)
        require(
            body.expectedInstanceVersion == q.get("instanceVersion"),
            rule_codes.STATE_CHANGED,
            "장비 버전을 확인하세요.",
        )
    require(body.quoteToken == token, rule_codes.STATE_CHANGED, "최신 견적을 확인하세요.")
    require(data.get("coins", 0) >= q["costP"], rule_codes.INSUFFICIENT_COINS, "제작 비용이 부족합니다.")
    if facility != FACILITY:
        from app.postgres_game_production import consume
        consume(data, q)
    for part in q.get("inputs", []):
        debit(data, part["group"], part["id"], part["quantity"])
    data[COINS] = pay_cost(data[COINS], q["costP"])
    cid, kind = str(uuid4()), q["kind"]
    ready = now + q["durationSeconds"]
    columns = "id,owner_player_id,facility_id,request_id,quote,started_at,ready_at"
    values = [cid, pid, facility, str(body.requestId), Jsonb(q), now, ready]
    if kind == REPAIR:
        row = owned(db, pid, body.targetId)
        reserved = change(db, row, "REPAIR_RESERVED", cid, now, reservation_id=cid)
        columns += ",instance_id,requested_version,reserved_version"
        values.extend([row["id"], row["state_version"], reserved["state_version"]])
    elif kind != REFINING:
        columns += ",definition_id"
        values.append(q["targetId"])
    placeholders = ",".join(["%s"] * len(values))
    inserted = db.execute(f"""INSERT INTO game.{TABLES[kind]} ({columns}) VALUES ({placeholders})
        ON CONFLICT (owner_player_id,request_id) DO NOTHING RETURNING id""", values).fetchone()
    require(inserted, rule_codes.IDEMPOTENCY_CONFLICT, "이미 사용된 계약 요청입니다.")
    return {"contractId": cid, "readyAt": ready, "kind": kind}


def order_matches(row, q, command):
    """누락된 형식을 가정해 원래 요청을 재구성한다. 주문 시 저장한 해시와 같을 때만 인정한다."""
    from app.order_commands import Craft, CityOrder, Refine, command_digest

    pid, rid = row["owner_player_id"], row["request_id"]
    facility = None if row["facility_id"] == FACILITY else row["facility_id"]
    result = command["result"]
    receipt = result["receipt"] if facility else result
    kind = q["kind"]
    if (result["ok"] is not True or result["requestId"] != rid or receipt["contractId"] != row["id"]
            or receipt["kind"] != kind or receipt["readyAt"] != row["ready_at"]
            or command["created"] != row["started_at"] or row["started_at"] + q["durationSeconds"] != row["ready_at"]):
        return False
    if kind == REPAIR:
        if (row["instance_id"] != q["targetId"] or row["requested_version"] != q["instanceVersion"]
                or row["reserved_version"] != row["requested_version"] + 1):
            return False
    elif kind != REFINING and row["definition_id"] != q["targetId"]:
        return False
    args = dict(expectedVersion=result["version"] - 1, requestId=rid, quantity=q["quantity"],
                quoteToken=quote_token(pid, q))
    if kind == REFINING:
        body = Refine(**args, collectionId=q["targetId"], grade=q["grade"])
        return command_digest(body, REFINE, rid) == command["hash"]
    args.update(kind=kind, targetId=q["targetId"], expectedInstanceVersion=q.get("instanceVersion"))
    if not facility:
        return command_digest(Craft(**args), ORDER, rid) == command["hash"]
    if q["facilityId"] != facility:
        return False
    # 기본 재료 주문과 명시적 선택 주문은 같은 견적을 만들 수 있다.
    for materials in (None, q.get("requiredMaterials")):
        body = CityOrder(**args, materialInputs=materials, batchInputs=q.get("requestedBatches"))
        if command_digest(body, CITY_ORDER, rid, facility) == command["hash"]:
            return True
    return False


def unclaimed_order(db, row):
    return db.execute("""SELECT hash,result,created FROM game.commands
        WHERE player=%s AND request_id=%s AND NOT EXISTS (
            SELECT FROM game.commands WHERE player=%s AND request_id=%s)""",
        (row["owner_player_id"], row["request_id"], row["owner_player_id"], CLAIM_PREFIX + row["id"])).fetchone()


def verified_quote(db, row, kind):
    """조회와 수령에 같은 판정을 사용한다. 저장 견적은 변경하지 않는다."""
    q = row["quote"]
    if not isinstance(q, dict) or q.get("kind") != kind:
        return None
    expected = FORMAT if row["facility_id"] == FACILITY else CITY_FORMAT
    if FORMAT_KEY in q:
        return q if q[FORMAT_KEY] == expected else None
    if kind == CRAFT and db.execute("SELECT 1 FROM game.equipment_instances WHERE origin_contract_id=%s",
                                    (row["id"],)).fetchone():
        return None
    if kind == REPAIR and not db.execute("""SELECT 1 FROM game.equipment_instances
        WHERE owner_player_id=%s AND id=%s AND reservation_id=%s AND state_version=%s
        AND retired_at IS NULL AND equipped_slot IS NULL""",
        (row["owner_player_id"], row["instance_id"], row["id"], row["reserved_version"])).fetchone():
        return None
    command = unclaimed_order(db, row)
    candidate = dict(q, format=expected)
    try:
        if command and order_matches(row, candidate, command):
            return candidate
    except (KeyError, TypeError, ValueError):
        # 이전 스키마의 견적과 영수증에는 필수 필드가 없거나 타입이 다를 수 있다.
        return None
    return None


def review_entry(row, kind):
    return dict(contractId=row["id"], kind=kind, readyAt=row["ready_at"], ready=False,
                status=REVIEW, message=GUIDANCE)


def contracts(db, pid, refining, now):
    result = []
    for kind, table in TABLES.items():
        if (kind == REFINING) != refining:
            continue
        rows = db.execute(
            f"""SELECT * FROM game.{table} WHERE owner_player_id=%s
                AND facility_id=%s AND claimed_at IS NULL""", (pid, FACILITY))
        for row in rows:
            q = verified_quote(db, row, kind)
            if q is None:
                result.append(review_entry(row, kind))
                continue
            result.append(dict(contractId=row["id"], quote=public_quote(q), kind=kind,
                               readyAt=row["ready_at"], ready=row["ready_at"] <= now))
    return sorted(result, key=lambda item: (item["readyAt"], item["contractId"]))


def claim(db, player, kind, cid, now, facility=FACILITY):
    pid, data = player["id"], player["data"]
    table = TABLES[kind]
    row = db.execute(
        f"""SELECT * FROM game.{table} WHERE id=%s AND owner_player_id=%s AND facility_id=%s
            FOR UPDATE""", (cid, pid, facility)).fetchone()
    require(row, rule_codes.NOT_FOUND, "계약을 찾을 수 없습니다.", 404)
    require(row["claimed_at"] is None, rule_codes.NOT_READY, "수령 가능한 계약이 아닙니다.")
    q = verified_quote(db, row, kind)
    require(q, REVIEW, GUIDANCE)
    require(now >= row["ready_at"], rule_codes.NOT_READY, "수령 가능한 계약이 아닙니다.")
    result = {"contractId": cid, "kind": kind}
    if kind == CRAFT:
        level = crafted_equipment_level(q.get(PRODUCTION_RESULT), row["definition_id"])
        spec = {**q["definition"], **level}
        iid = str(uuid4())
        item = db.execute(
            """INSERT INTO game.equipment_instances(id,owner_player_id,definition_id,definition_version,
            definition_snapshot,current_durability,max_durability,created_at,origin_contract_id)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (
                iid,
                pid,
                q["targetId"],
                spec["version"],
                Jsonb(spec),
                spec["maxDurability"],
                spec["maxDurability"],
                now,
                cid,
            ),
        ).fetchone()
        history(db, item, "ACQUIRED", cid, now)
        db.execute(
            "UPDATE game.equipment_craft_contracts SET claimed_at=%s,instance_id=%s WHERE id=%s",
            (now, iid, cid),
        )
        return dict(result, instanceId=iid)
    if kind == REPAIR:
        item = owned(db, pid, row["instance_id"])
        require(
            item["reservation_id"] == cid and item["state_version"] == row["reserved_version"]
            and item["current_durability"] == q["before"]["currentDurability"]
            and item["max_durability"] == q["before"]["maxDurability"],
            rule_codes.STATE_CHANGED,
            "수리 예약 정보가 변경되었습니다.",
        )
        change(
            db,
            item,
            "REPAIRED",
            cid,
            now,
            reservation_id=None,
            current_durability=q["after"],
            max_durability=q["after"],
        )
        result.update(instanceId=item["id"])
    elif facility != FACILITY and PRODUCTION_RESULT in q:
        from app.postgres_game_production import deliver
        deliver(data, cid, q)
        result.update(itemId=q["outputId"], quantity=q["quantity"], batchId=cid)
    else:
        stock = data.setdefault("refinedMaterials" if kind == REFINING else "consumables", {})
        key = q["outputId"]
        count = stock.get(key, 0) + q["quantity"]
        if kind == item_codes.CONSUMABLE:
            require(count <= q["definition"]["stackLimit"], rule_codes.STACK_LIMIT, "가방의 소모품을 먼저 사용하세요.")
        stock[key] = count
        result.update(itemId=key, quantity=q["quantity"])
    db.execute(f"UPDATE game.{table} SET claimed_at=%s WHERE id=%s", (now, cid))
    return result
