"""일반·도시 공방이 공유하는 견적 산출과 견적 토큰."""

from app.domain import world_gear
from app.domain import item_codes
import json
from hashlib import sha256

from slime_engine.costs import scale_amount_up

from app import rule_codes
from app.postgres_game_inventory import catalog, owned
from app.rule_errors import require

FACILITY = "community"
FORMAT_KEY = "format"
FORMAT = "community-workshop-1"
CITY_FORMAT = "city-workshop-1"
REPAIR = item_codes.REPAIR
REFINING = "refining"
CRAFT = item_codes.CRAFT
MINIMUM_FEE = "minimumFeeP"
FEE_PERCENT = "feePercentOfReferencePrice"
REFERENCE_PRICE = "referencePriceP"
VALUE = "valueP"
CURRENT_DURABILITY = "current_durability"
POINTS_PER_COIN = "missingPointsPerP"
MINIMUM_COST = "minimumCostP"


def unit_fee(price: int, policy: dict) -> int:
    """일반·도시 공방 모두 한 개의 수수료를 올림하고 최저액을 적용한 뒤 수량을 곱한다."""
    fee = scale_amount_up(price, numerator=policy[FEE_PERCENT], denominator=100)
    return max(policy[MINIMUM_FEE], fee)


def quote(db, pid, kind, target, quantity=1, grade=None, *, world=False):
    require(world or target not in world_gear.PRODUCTS, rule_codes.INVALID_RECIPE, "오픈월드 공방에서 제작하세요.")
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
        policy = items[REPAIR]
        maximum = row["max_durability"]
        after = maximum - policy["maximumLoss"]
        require(
            quantity == 1
            and not row["equipped_slot"]
            and not row["reservation_id"]
            and maximum >= policy["minimumMaximumBeforeRepair"]
            and after > row[CURRENT_DURABILITY],
            rule_codes.INVALID_REPAIR,
            "해제한 장비의 수리 가능 여부를 확인하세요.",
        )
        missing = maximum - row[CURRENT_DURABILITY]
        price = scale_amount_up(missing, numerator=1, denominator=policy[POINTS_PER_COIN])
        q.update(
            instanceVersion=row["state_version"],
            before=dict(currentDurability=row[CURRENT_DURABILITY], maxDurability=maximum),
            after=after,
            costP=max(policy[MINIMUM_COST], price),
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
        price = spec[REFERENCE_PRICE] if kind == CRAFT else spec[VALUE]
        fee = unit_fee(price, policy)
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
        if kind == item_codes.CONSUMABLE:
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
