"""도시 시설 방문 검증과 도시별 정제 계약."""
from app.domain import raw_stock
from app.domain.rewards import COINS, pay_cost
from app import rule_codes
from app.domain import game_states
from functools import lru_cache
from hashlib import sha256
import json
from uuid import uuid4

import yaml
from psycopg.types.json import Jsonb

from app.application.world_access import require_current_channel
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
    require_current_channel(player)
    spec = facilities().get(facility)
    require(spec and spec["kind"] == kind, rule_codes.FACILITY_NOT_FOUND, "시설을 확인하세요.", 404)
    city = spec["cityId"]
    field = fields.get(city, {})
    data = player["data"]
    entrance = next((b["entrance"] for b in field.get("facilities", []) if b.get("facilityId") == facility), None)
    require(entrance and data.get("position") == entrance and data.get("mode") == game_states.PLAYER_FIELD
            and not data.get("battleId") and not player["active"] and db.execute("""
            SELECT 1 FROM game.channels c JOIN game.channel_directory d ON c.id=d.channel_id
            WHERE c.id=%s AND d.map_definition_id=%s AND c.data->>'mapDefinitionId'=d.map_definition_id
            AND c.data->>'status'='OPEN'""", (player["channel"], city)).fetchone(),
            rule_codes.FACILITY_ACCESS_REQUIRED, "해당 도시의 시설 입구를 방문하세요.")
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
    require(entry and grade in entry["outputs"], rule_codes.INVALID_RECIPE, "정제 품목과 등급을 확인하세요.")
    rule = rules["refining"]["gradeRules"][grade]
    return dict(policyVersion=rules["refining"]["version"], grade=grade, outputQuantity=quantity,
                inputQuantity=rule["inputQuantity"] * quantity, costP=rule["costP"] * quantity,
                durationSeconds=rule["durationSeconds"] * quantity, catalogVersion=rules["refiningVersion"],
                recipeVersion=entry["version"], collectionId=key, processingMethod=entry["processingMethod"],
                outputMaterial=entry["outputs"][grade])


def refining_quote(player, facility, key, grade, quantity):
    policy = refining_catalog(facility)
    require(grade in policy["grades"], rule_codes.INVALID_RECIPE, "도시에서 지원하는 등급을 선택하세요.")
    data = player["data"]
    q = recipe(key, grade, quantity)
    q.update(cityId=policy["cityId"], citySize=policy["citySize"], cityPolicyVersion=policy["cityPolicyVersion"],
             facilityId=facility, ownerId=player["id"], ownedQuantity=raw_stock.available(data, key))
    token = sha256(json.dumps(q, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return dict(quote=q, quoteToken=token, playerVersion=data["version"], ownedCoins=data["coins"])


def receipt(row):
    return dict(contractId=row["id"], facilityId=row["facility_id"], quote=row["quote"],
                startedAt=row["started_at"], readyAt=row["ready_at"])


def create_refining(db, player, facility, body, now):
    estimate = refining_quote(player, facility, body.collectionId, body.grade, body.quantity)
    require(body.quoteToken == estimate["quoteToken"], rule_codes.STATE_CHANGED, "최신 견적을 확인하세요.")
    q, data = estimate["quote"], player["data"]
    require(data["coins"] >= q["costP"], rule_codes.INSUFFICIENT_COINS, "정제 비용이 부족합니다.")
    debit(data, "materials", body.collectionId, q["inputQuantity"])
    data[COINS] = pay_cost(data[COINS], q["costP"])
    row = db.execute("""INSERT INTO game.refining_contracts
        (id,owner_player_id,facility_id,request_id,quote,started_at,ready_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (owner_player_id,request_id) DO NOTHING RETURNING *""",
        (str(uuid4()), player["id"], facility, str(body.requestId), Jsonb(q), now, now + q["durationSeconds"])).fetchone()
    require(row, rule_codes.IDEMPOTENCY_CONFLICT, "이미 사용한 정제 요청입니다.")
    return receipt(row)


def verified_refining(db, row):
    """도시 정제에는 형식 태그가 없다. 접수 때 보관한 전체 영수증으로 지급 대상을 확인한다."""
    from app.postgres_game_workshop import CLAIM_PREFIX
    q = row["quote"]
    if (not isinstance(q, dict) or q.get("ownerId") != row["owner_player_id"]
            or q.get("facilityId") != row["facility_id"] or type(q.get("outputQuantity")) is not int
            or q["outputQuantity"] <= 0 or not isinstance(q.get("outputMaterial"), dict)
            or not isinstance(q["outputMaterial"].get("materialId"), str)):
        return False
    return db.execute("""SELECT 1 FROM game.commands WHERE player=%s AND request_id=%s
        AND result->'receipt'=%s AND NOT EXISTS (
            SELECT FROM game.commands WHERE player=%s AND request_id=%s)""",
        (row["owner_player_id"], row["request_id"], Jsonb(receipt(row)),
         row["owner_player_id"], CLAIM_PREFIX + row["id"])).fetchone() is not None


def claim_refining(db, player, facility, cid, now):
    row = db.execute("""SELECT * FROM game.refining_contracts
        WHERE id=%s AND owner_player_id=%s AND facility_id=%s FOR UPDATE""",
        (str(cid), player["id"], facility)).fetchone()
    require(row, rule_codes.NOT_FOUND, "정제 계약을 확인하세요.", 404)
    from app.postgres_game_workshop import GUIDANCE, REVIEW
    require(row["claimed_at"] is None, rule_codes.NOT_READY, "수령 가능 상태를 확인하세요.")
    require(verified_refining(db, row), REVIEW, GUIDANCE)
    require(now >= row["ready_at"], rule_codes.NOT_READY, "수령 가능 상태를 확인하세요.")
    q = row["quote"]
    item, count = q["outputMaterial"]["materialId"], q["outputQuantity"]
    stock = player["data"].setdefault("refinedMaterials", {})
    stock[item] = stock.get(item, 0) + count
    db.execute("UPDATE game.refining_contracts SET claimed_at=%s WHERE id=%s", (now, str(cid)))
    return dict(contractId=str(cid), materialId=item, quantity=count, claimedAt=now)


def page(db, player, facility, kind, after, now):
    from app.postgres_game_workshop import REFINING, REPAIR, TABLES, public_quote, verified_quote, review_entry

    table = TABLES[kind]
    args = (player["id"], facility)
    cursor = str(after) if after else ""
    if cursor:
        require(db.execute(f"SELECT 1 FROM game.{table} WHERE owner_player_id=%s AND facility_id=%s AND id=%s",
                           (*args, cursor)).fetchone(), rule_codes.NOT_FOUND, "계약 커서를 확인하세요.", 404)
    rows = db.execute(f"""SELECT * FROM game.{table} WHERE owner_player_id=%s AND facility_id=%s
        AND id>%s ORDER BY id LIMIT 51""", (*args, cursor)).fetchall()
    # 저장 견적과 검증 토큰은 유지하고 현재 소유한 장비의 표시명만 응답에 더한다.
    repair_names = {}
    if kind == REPAIR and rows:
        equipment = db.execute("""SELECT id, definition_snapshot FROM game.equipment_instances
            WHERE owner_player_id=%s AND id=ANY(%s)""",
            (player["id"], [row["instance_id"] for row in rows[:50]])).fetchall()
        for gear in equipment:
            spec = gear["definition_snapshot"]
            if spec.get("name") and spec.get("englishName"):
                repair_names[gear["id"]] = dict(name=spec["name"], englishName=spec["englishName"])
    entries, reviews = [], []
    for row in rows[:50]:
        item = receipt(row)
        if kind == REFINING:
            if row["claimed_at"] is None and not verified_refining(db, row):
                reviews.append(review_entry(row, kind))
                continue
        else:
            q = row["quote"] if row["claimed_at"] is not None else verified_quote(db, row, kind)
            if q is None:
                reviews.append(review_entry(row, kind))
                continue
            item.update(kind=kind, quote=public_quote(q))
            if kind == REPAIR and row["instance_id"] in repair_names:
                item["quote"]["definitionSnapshot"] = repair_names[row["instance_id"]]
        status = "CLAIMED" if row["claimed_at"] is not None else "READY" if now >= row["ready_at"] else "IN_PROGRESS"
        entries.append(dict(item, claimedAt=row["claimed_at"], status=status))
    return dict(serverTime=now, playerVersion=player["data"]["version"], entries=entries, reviewRequired=reviews,
                nextCursor=rows[49]["id"] if len(rows) > 50 else None)
