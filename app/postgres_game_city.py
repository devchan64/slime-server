"""도시 시설 방문 검증과 도시별 정제 계약."""
from functools import lru_cache
from hashlib import sha256
import json
from uuid import uuid4

import yaml
from psycopg.types.json import Jsonb

from app.content_release import collect
from app.postgres_game_inventory import catalog, debit
from app.rule_errors import require


@lru_cache(maxsize=1)
def facilities():
    files = collect()

    def read(name):
        return yaml.safe_load(files["ledger/cities/" + name])["data"]

    return {key: read(path) for key, path in read("index.yaml")["includes"]["facilities"].items()}


def visit(db, fields, player, facility, kind="workshop"):
    spec = facilities().get(facility)
    require(spec and spec["kind"] == kind, "FACILITY_NOT_FOUND", "시설을 확인하세요.", 404)
    city = spec["cityId"]
    field = fields.get(city, {})
    data = player["data"]
    entrance = next((b["entrance"] for b in field.get("facilities", []) if b.get("facilityId") == facility), None)
    require(entrance and data.get("position") == entrance and data.get("mode") == "FIELD"
            and not data.get("battleId") and not player["active"] and db.execute("""
            SELECT 1 FROM game.channels c JOIN game.channel_directory d ON c.id=d.channel_id
            WHERE c.id=%s AND d.map_definition_id=%s AND c.data->>'mapDefinitionId'=d.map_definition_id
            AND c.data->>'status'='OPEN'""", (player["channel"], city)).fetchone(),
            "FACILITY_ACCESS_REQUIRED", "해당 도시의 시설 입구를 방문하세요.")
    return city


def refining_catalog(facility):
    rules = catalog()
    city = facilities()[facility]["cityId"]
    sizes = rules["citySizes"]
    size = sizes["cities"].get(city)
    grades = rules["refining"]["cityGrades"].get(size, [])
    recipes = [recipe(key, grade, 1) for key, entry in rules["collections"].items()
               for grade in grades if grade in entry["outputs"]]
    return dict(facilityId=facility, cityId=city, citySize=size, available=size is not None,
                unavailableReason=None if size else "CITY_SIZE_UNASSIGNED", cityPolicyVersion=sizes["version"],
                catalogVersion=rules["refiningVersion"], policyVersion=rules["refining"]["version"],
                grades=grades, entries=recipes)


def recipe(key, grade, quantity):
    rules = catalog()
    entry = rules["collections"].get(key)
    require(entry and grade in entry["outputs"], "INVALID_RECIPE", "정제 품목과 등급을 확인하세요.")
    rule = rules["refining"]["gradeRules"][grade]
    return dict(policyVersion=rules["refining"]["version"], grade=grade, outputQuantity=quantity,
                inputQuantity=rule["inputQuantity"] * quantity, costP=rule["costP"] * quantity,
                durationSeconds=rule["durationSeconds"] * quantity, catalogVersion=rules["refiningVersion"],
                recipeVersion=entry["version"], collectionId=key, processingMethod=entry["processingMethod"],
                outputMaterial=entry["outputs"][grade])


def refining_quote(player, facility, key, grade, quantity):
    policy = refining_catalog(facility)
    require(grade in policy["grades"], "INVALID_RECIPE", "도시에서 지원하는 등급을 선택하세요.")
    data = player["data"]
    q = recipe(key, grade, quantity)
    q.update(cityId=policy["cityId"], citySize=policy["citySize"], cityPolicyVersion=policy["cityPolicyVersion"],
             facilityId=facility, ownerId=player["id"], ownedQuantity=data.get("materials", {}).get(key, 0))
    token = sha256(json.dumps(q, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return dict(quote=q, quoteToken=token, playerVersion=data["version"], ownedCoins=data["coins"])


def receipt(row):
    return dict(contractId=row["id"], facilityId=row["facility_id"], quote=row["quote"],
                startedAt=row["started_at"], readyAt=row["ready_at"])


def create_refining(db, player, facility, body, now):
    estimate = refining_quote(player, facility, body.collectionId, body.grade, body.quantity)
    require(body.quoteToken == estimate["quoteToken"], "STATE_CHANGED", "최신 견적을 확인하세요.")
    q, data = estimate["quote"], player["data"]
    require(data["coins"] >= q["costP"], "INSUFFICIENT_COINS", "정제 비용이 부족합니다.")
    debit(data, "materials", body.collectionId, q["inputQuantity"])
    data["coins"] -= q["costP"]
    row = db.execute("""INSERT INTO game.refining_contracts
        (id,owner_player_id,facility_id,request_id,quote,started_at,ready_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (owner_player_id,request_id) DO NOTHING RETURNING *""",
        (str(uuid4()), player["id"], facility, str(body.requestId), Jsonb(q), now, now + q["durationSeconds"])).fetchone()
    require(row, "IDEMPOTENCY_CONFLICT", "이미 사용한 정제 요청입니다.")
    return receipt(row)


def claim_refining(db, player, facility, cid, now):
    row = db.execute("""SELECT * FROM game.refining_contracts
        WHERE id=%s AND owner_player_id=%s AND facility_id=%s FOR UPDATE""",
        (str(cid), player["id"], facility)).fetchone()
    require(row, "NOT_FOUND", "정제 계약을 확인하세요.", 404)
    require(row["claimed_at"] is None and now >= row["ready_at"], "NOT_READY", "수령 가능 상태를 확인하세요.")
    q = row["quote"]
    item, count = q["outputMaterial"]["materialId"], q["outputQuantity"]
    stock = player["data"].setdefault("refinedMaterials", {})
    stock[item] = stock.get(item, 0) + count
    db.execute("UPDATE game.refining_contracts SET claimed_at=%s WHERE id=%s", (now, str(cid)))
    return dict(contractId=str(cid), materialId=item, quantity=count, claimedAt=now)


def page(db, player, facility, kind, after, now):
    from app.postgres_game_workshop import TABLES, public_quote

    table = TABLES[kind]
    args = (player["id"], facility)
    cursor = str(after) if after else ""
    if cursor:
        require(db.execute(f"SELECT 1 FROM game.{table} WHERE owner_player_id=%s AND facility_id=%s AND id=%s",
                           (*args, cursor)).fetchone(), "NOT_FOUND", "계약 커서를 확인하세요.", 404)
    rows = db.execute(f"""SELECT * FROM game.{table} WHERE owner_player_id=%s AND facility_id=%s
        AND id>%s ORDER BY id LIMIT 51""", (*args, cursor)).fetchall()
    entries = []
    for row in rows[:50]:
        item = receipt(row)
        if kind != "refining":
            item.update(kind=kind, quote=public_quote(row["quote"]))
        status = "CLAIMED" if row["claimed_at"] is not None else "READY" if now >= row["ready_at"] else "IN_PROGRESS"
        entries.append(dict(item, claimedAt=row["claimed_at"], status=status))
    return dict(serverTime=now, playerVersion=player["data"]["version"], entries=entries,
                nextCursor=rows[49]["id"] if len(rows) > 50 else None)
