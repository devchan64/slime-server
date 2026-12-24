"""샘플 공방과 도시 공방의 공통 계약 저장 및 수령."""

import json
from hashlib import sha256
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.postgres_game_inventory import catalog, change, debit, history, owned
from app.rule_errors import require

FACILITY = "community"
FORMAT = "community-workshop-1"
TABLES = {
    "refining": "refining_contracts",
    "material": "material_craft_contracts",
    "craft": "equipment_craft_contracts",
    "consumable": "consumable_craft_contracts",
    "repair": "equipment_repair_contracts",
}


def quote(db, pid, kind, target, quantity=1, grade=None):
    items = catalog()
    q = {"format": FORMAT, "kind": kind, "targetId": target, "quantity": quantity, "inputs": []}
    if kind == "refining":
        output = items["collections"].get(target, {}).get("outputs", {}).get(grade)
        require(output and target in items["materials"], "INVALID_RECIPE", "정제 품목과 등급을 확인하세요.")
        rule = items["refining"]["gradeRules"][grade]
        q.update(
            grade=grade,
            outputId=output["materialId"],
            name=output["name"],
            inputs=[{"group": "materials", "id": target, "quantity": rule["inputQuantity"] * quantity}],
            costP=rule["costP"] * quantity,
            durationSeconds=rule["durationSeconds"] * quantity,
        )
    elif kind == "repair":
        row = owned(db, pid, target)
        policy = items["repair"]
        maximum = row["max_durability"]
        after = maximum - policy["maximumLoss"]
        require(
            quantity == 1
            and not row["equipped_slot"]
            and not row["reservation_id"]
            and maximum >= policy["minimumMaximumBeforeRepair"]
            and after > row["current_durability"],
            "INVALID_REPAIR",
            "해제한 장비의 수리 가능 여부를 확인하세요.",
        )
        divisor = policy["missingPointsPerP"]
        price = (maximum - row["current_durability"] + divisor - 1) // divisor
        q.update(
            instanceVersion=row["state_version"],
            before=dict(currentDurability=row["current_durability"], maxDurability=maximum),
            after=after,
            costP=max(policy["minimumCostP"], price),
            durationSeconds=policy["durationSeconds"],
        )
    else:
        policy = items[kind + "Policy"]
        spec = items["craft" if kind == "craft" else "consumables"].get(target)
        require(
            spec and (quantity == 1 if kind == "craft" else target in policy["itemIds"]),
            "INVALID_RECIPE",
            "제작 품목과 수량을 확인하세요.",
        )
        price = spec["referencePriceP"] if kind == "craft" else spec["valueP"]
        fee = max(policy["minimumFeeP"], (price * policy["feePercentOfReferencePrice"] + 99) // 100)
        for part in spec["recipe"]:
            key = part["materialId"]
            group = "materials" if key in items["materials"] else "refinedMaterials"
            q["inputs"].append({"group": group, "id": key, "quantity": part["quantity"] * quantity})
        q.update(
            name=spec["name"],
            outputId=target,
            costP=fee * quantity,
            durationSeconds=spec["craftSeconds"] * quantity,
            definition=spec,
        )
        if kind == "consumable":
            require(quantity <= spec["stackLimit"], "STACK_LIMIT", "한 계약의 수량 한도를 초과했습니다.")
    token = sha256(json.dumps([FACILITY, pid, q], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return q, token


def public_quote(q):
    result = {k: v for k, v in q.items() if k not in ("definition", "format")}
    if q.get("format") == "city-workshop-1":
        if q["kind"] == "repair":
            result["after"] = dict(currentDurability=q["after"], maxDurability=q["after"])
        else:
            spec = q["definition"]
            result["definitionSnapshot"] = {k: spec[k] for k in ("name", "englishName", "effect") if k in spec}
    return result


def create(db, player, body, now, facility=FACILITY):
    pid, data = player["id"], player["data"]
    if facility != FACILITY:
        from app.postgres_game_production import quote as production_quote
        q, token = production_quote(db, player, facility, body.kind, body.targetId, body.quantity,
                                    body.materialInputs, body.batchInputs)
        require(body.expectedInstanceVersion == q.get("instanceVersion"), "STATE_CHANGED", "장비 버전을 확인하세요.")
    elif hasattr(body, "collectionId"):
        q, token = quote(db, pid, "refining", body.collectionId, body.quantity, body.grade)
    else:
        q, token = quote(db, pid, body.kind, body.targetId, body.quantity)
        require(
            body.expectedInstanceVersion == q.get("instanceVersion"),
            "STATE_CHANGED",
            "장비 버전을 확인하세요.",
        )
    require(body.quoteToken == token, "STATE_CHANGED", "최신 견적을 확인하세요.")
    require(data.get("coins", 0) >= q["costP"], "INSUFFICIENT_COINS", "제작 비용이 부족합니다.")
    if facility != FACILITY:
        from app.postgres_game_production import consume
        consume(data, q)
    for part in q.get("inputs", []):
        debit(data, part["group"], part["id"], part["quantity"])
    data["coins"] -= q["costP"]
    cid, kind = str(uuid4()), q["kind"]
    ready = now + q["durationSeconds"]
    columns = "id,owner_player_id,facility_id,request_id,quote,started_at,ready_at"
    values = [cid, pid, facility, str(body.requestId), Jsonb(q), now, ready]
    if kind == "repair":
        row = owned(db, pid, body.targetId)
        reserved = change(db, row, "REPAIR_RESERVED", cid, now, reservation_id=cid)
        columns += ",instance_id,requested_version,reserved_version"
        values.extend([row["id"], row["state_version"], reserved["state_version"]])
    elif kind != "refining":
        columns += ",definition_id"
        values.append(q["targetId"])
    placeholders = ",".join(["%s"] * len(values))
    inserted = db.execute(f"""INSERT INTO game.{TABLES[kind]} ({columns}) VALUES ({placeholders})
        ON CONFLICT (owner_player_id,request_id) DO NOTHING RETURNING id""", values).fetchone()
    require(inserted, "IDEMPOTENCY_CONFLICT", "이미 사용된 계약 요청입니다.")
    return {"contractId": cid, "readyAt": ready, "kind": kind}


def contracts(db, pid, refining, now):
    result = []
    for kind, table in TABLES.items():
        if (kind == "refining") != refining:
            continue
        rows = db.execute(
            f"""SELECT id,quote,ready_at FROM game.{table} WHERE owner_player_id=%s
                           AND facility_id=%s AND claimed_at IS NULL AND quote->>'format'=%s""",
            (pid, FACILITY, FORMAT),
        )
        result.extend(
            {
                "contractId": r["id"],
                "quote": public_quote(r["quote"]),
                "kind": kind,
                "readyAt": r["ready_at"],
                "ready": r["ready_at"] <= now,
            }
            for r in rows
        )
    return sorted(result, key=lambda item: (item["readyAt"], item["contractId"]))


def claim(db, player, kind, cid, now, facility=FACILITY):
    pid, data = player["id"], player["data"]
    table = TABLES[kind]
    row = db.execute(
        f"""SELECT * FROM game.{table} WHERE id=%s AND owner_player_id=%s AND facility_id=%s
                         AND quote->>'format'=%s FOR UPDATE""",
        (cid, pid, facility, FORMAT if facility == FACILITY else "city-workshop-1"),
    ).fetchone()
    require(row and row["quote"]["kind"] == kind, "NOT_FOUND", "계약을 찾을 수 없습니다.", 404)
    require(not row["claimed_at"] and now >= row["ready_at"], "NOT_READY", "수령 가능한 계약이 아닙니다.")
    q = row["quote"]
    result = {"contractId": cid, "kind": kind}
    if kind == "craft":
        spec = q["definition"]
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
    if kind == "repair":
        item = owned(db, pid, row["instance_id"])
        require(
            item["reservation_id"] == cid and item["state_version"] == row["reserved_version"],
            "STATE_CHANGED",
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
    elif facility != FACILITY and "productionResult" in q:
        from app.postgres_game_production import deliver
        deliver(data, cid, q)
        result.update(itemId=q["outputId"], quantity=q["quantity"], batchId=cid)
    else:
        stock = data.setdefault("refinedMaterials" if kind == "refining" else "consumables", {})
        key = q["outputId"]
        count = stock.get(key, 0) + q["quantity"]
        if kind == "consumable":
            require(count <= q["definition"]["stackLimit"], "STACK_LIMIT", "가방의 소모품을 먼저 사용하세요.")
        stock[key] = count
        result.update(itemId=key, quantity=q["quantity"])
    db.execute(f"UPDATE game.{table} SET claimed_at=%s WHERE id=%s", (now, cid))
    return result
