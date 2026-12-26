"""일반·도시 공방이 공유하는 견적 산출과 견적 토큰."""

FACILITY = "community"
FORMAT_KEY = "format"
import json
from hashlib import sha256

from app import rule_codes
from app.postgres_game_inventory import catalog, owned
from app.rule_errors import require

FORMAT = "community-workshop-1"


CITY_FORMAT = "city-workshop-1"


REPAIR = "repair"


REFINING = "refining"


CRAFT = "craft"


def quote(db, pid, kind, target, quantity=1, grade=None):
    items = catalog()
    q = {"format": FORMAT, "kind": kind, "targetId": target, "quantity": quantity, "inputs": []}
    if kind == REFINING:
        output = items["collections"].get(target, {}).get("outputs", {}).get(grade)
        require(
            output and target in items["materials"],
            rule_codes.INVALID_RECIPE,
            "정제 품목과 등급을 확인하세요.",
        )
        rule = items["refining"]["gradeRules"][grade]
        q.update(
            grade=grade,
            outputId=output["materialId"],
            name=output["name"],
            inputs=[{"group": "materials", "id": target, "quantity": rule["inputQuantity"] * quantity}],
            costP=rule["costP"] * quantity,
            durationSeconds=rule["durationSeconds"] * quantity,
        )
    elif kind == REPAIR:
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
            rule_codes.INVALID_REPAIR,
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
        spec = items["craft" if kind == CRAFT else "consumables"].get(target)
        require(
            spec and (quantity == 1 if kind == CRAFT else target in policy["itemIds"]),
            rule_codes.INVALID_RECIPE,
            "제작 품목과 수량을 확인하세요.",
        )
        price = spec["referencePriceP"] if kind == CRAFT else spec["valueP"]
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
            require(
                quantity <= spec["stackLimit"], rule_codes.STACK_LIMIT, "한 계약의 수량 한도를 초과했습니다."
            )
    return q, quote_token(pid, q)


def quote_token(pid, q):
    parts = [pid, q] if q[FORMAT_KEY] == CITY_FORMAT else [FACILITY, pid, q]
    return sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def public_quote(q):
    result = {k: v for k, v in q.items() if k not in ("definition", "format")}
    if q.get(FORMAT_KEY) == CITY_FORMAT:
        if q["kind"] == REPAIR:
            result["after"] = dict(currentDurability=q["after"], maxDurability=q["after"])
        else:
            spec = q["definition"]
            result["definitionSnapshot"] = {
                k: spec[k] for k in ("name", "englishName", "effect") if k in spec
            }
    return result
