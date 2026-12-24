"""도시 공방의 품질 계산, 부족 재료 견적, 배치 소비와 생산 이력."""
from copy import deepcopy
from fractions import Fraction
from functools import lru_cache
from hashlib import sha256
import json

import yaml

from app.content_release import collect
from app.postgres_game_inventory import catalog, debit
from app.rule_errors import require


@lru_cache(maxsize=1)
def policies():
    files = collect()

    def read(path):
        return yaml.safe_load(files["ledger/" + path + ".yaml"])["data"]

    production = {name: read("items/production/" + name) for name in (
        "material-recipes", "equipment-material-recipes", "consumable-batch-recipes", "performance", "level-policy")}
    production.update({name: read("economy/" + name) for name in (
        "guild-material-prices", "refined-material-prices", "crafting-material-substitution")})
    return production


def recipes(kind):
    if kind == "material":
        return policies()["material-recipes"]["items"]
    if kind == "consumable":
        return {k: catalog()["consumables"][k] for k in catalog()["consumablePolicy"]["itemIds"]}
    return catalog()["craft"]


def family(key):
    return sorted({o["materialId"] for entry in catalog()["collections"].values()
                   if key in {v["materialId"] for v in entry["outputs"].values()} for o in entry["outputs"].values()})


def slots(kind, key, spec):
    if kind == "material":
        return spec["version"], [dict(materialId=spec["defaultMaterialId"], quantity=spec["requiredQuantity"],
            source="refined_material", contributionWeight=spec["contributionWeight"],
            allowedMaterialIds=spec["allowedMaterialIds"])]
    table = "equipment-material-recipes" if kind == "craft" else "consumable-batch-recipes"
    custom = policies()[table]["items"].get(key)
    if custom:
        return custom["version"], custom["slots"]
    result = []
    for part in spec["recipe"]:
        item = part["materialId"]
        refined = item in catalog()["refinedMaterials"]
        weight = 1 if kind == "craft" else spec.get("productionQualityWeights", {}).get(item, 0)
        result.append(dict(part, source="refined_material" if refined else "inventory_material",
                           contributionWeight=weight, allowedMaterialIds=family(item) if weight or
                           spec.get("productionQualityWeights") else [item]))
    return spec.get("version", 1), result


def names(spec):
    return dict(ko=spec["name"], en=spec.get("englishName", spec["name"]))


def group(key):
    return "refinedMaterials" if key in catalog()["refinedMaterials"] else "materials"


def options(data, kind, key, spec):
    _, parts = slots(kind, key, spec)
    choices, batches = [], []
    for part in parts:
        default = part["materialId"]
        if part["source"] == "production_batch":
            batches.append(dict(materialId=default, requiredQuantity=part["quantity"],
                nameTranslations=names(recipes("material")[default]), choices=[
                    dict(batchId=b["batchId"], ownedQuantity=b["quantity"], itemLevel=b["productionResult"]["itemLevel"])
                    for b in data.get("productionBatches", []) if b["productionResult"]["productId"] == default]))
            continue
        slot = dict(slotId=default, requiredQuantity=part["quantity"], defaultMaterialId=default, choices=[])
        if part["source"] == "inventory_material":
            slot["source"] = part["source"]
        for item in part.get("allowedMaterialIds", [default]):
            record = catalog()[group(item)][item]
            slot["choices"].append(dict(materialId=item, grade=record.get("grade"),
                nameTranslations=names(record), ownedQuantity=data.get(group(item), {}).get(item, 0)))
        choices.append(slot)
    entry = dict(id=key, name=spec["name"], englishName=spec["englishName"])
    if batches:
        entry.update(batchSlots=batches, materialSlots=choices)
    elif len(choices) == 1:
        entry["materialSelection"] = choices[0]
    elif spec.get("productionQualityWeights"):
        entry["materialSlots"] = choices
    return entry


def inputs(values, key):
    result = {getattr(v, key): v.quantity for v in values or []}
    require(len(result) == len(values or []), "INVALID_RECIPE", "중복된 재료 선택입니다.")
    return result


def select(data, kind, key, spec, count, materials, batches):
    version, parts = slots(kind, key, spec)
    selection = inputs(materials, "materialId")
    chosen = inputs(batches, "batchId")
    stock = {b["batchId"]: b for b in data.get("productionBatches", [])}
    policy = policies()["level-policy"]
    weighted, weight = Fraction(0), 0
    needed, origins = [], []
    for part in parts:
        item = part["materialId"]
        total = part["quantity"] * count
        quantity, score = 0, Fraction(0)
        if part["source"] == "production_batch":
            for bid in sorted(list(chosen)):
                batch = stock.get(bid)
                if not batch or batch["productionResult"]["productId"] != item:
                    continue
                amount = chosen.pop(bid)
                require(amount <= batch["quantity"] and batch["productionResult"]["usage"] == "material",
                        "INVALID_RECIPE", "사용 가능한 중간재 배치를 선택하세요.")
                quality = batch["productionResult"]["quality"]
                score += amount * Fraction(quality["numerator"], quality["denominator"])
                quantity += amount
                origins.append(dict(materialId=item, quantity=amount, sourceBatchId=bid))
        else:
            for mid in part.get("allowedMaterialIds", [item]):
                amount = selection.pop(mid, 0) if materials else (total if mid == item else 0)
                if not amount:
                    continue
                quantity += amount
                grade = catalog()["refinedMaterials"].get(mid, {}).get("grade")
                score += amount * (policy["gradeScores"][grade] if grade else 1)
                needed.append(dict(materialId=mid, quantity=amount))
                origins.append(dict(materialId=mid, quantity=amount, sourceBatchId=None))
        require(quantity == total, "INVALID_RECIPE", "레시피의 재료와 수량을 확인하세요.")
        weighted += score / total * part["contributionWeight"]
        weight += part["contributionWeight"]
    require(not selection and not chosen, "INVALID_RECIPE", "레시피에 없는 재료입니다.")
    result = dict(recipeId=key, recipeVersion=version, requiredMaterials=needed, materialOrigins=origins)
    if batches:
        result["requestedBatches"] = [b.model_dump() for b in batches]
    if weight:
        quality = weighted / weight
        threshold = policy["secondLevelThreshold"]
        level = 1 + int(quality >= Fraction(threshold["numerator"], threshold["denominator"]))
        perf = policies()["performance"]["items"][key]
        result["productionResult"] = dict(productId=key, usage=perf["usage"], itemLevel=level,
            levelPolicyVersion=policy["version"], performanceVersion=perf["version"],
            quality=dict(numerator=quality.numerator, denominator=quality.denominator),
            performance=perf["levels"][str(level)])
    return result


def price(q, data):
    guild = policies()["guild-material-prices"]
    refined = policies()["refined-material-prices"]
    pricing = dict(policies()["crafting-material-substitution"], guildPriceVersion=guild["version"])
    value, allocation = 0, []
    for part in q["requiredMaterials"]:
        key = part["materialId"]
        owned = data.get(group(key), {}).get(key, 0)
        used = min(part["quantity"], owned)
        missing = part["quantity"] - used
        if key in refined["prices"]:
            pricing["refinedPriceVersion"] = refined["version"]
            unit = refined["prices"][key]
        else:
            unit = guild["prices"][key]
        allocation.append(dict(part, ownedQuantity=owned, consumedQuantity=used, missingQuantity=missing, unitPriceP=unit))
        value += unit * missing
    cost = -(-value * pricing["numerator"] // pricing["denominator"])
    q.update(baseCostP=q["costP"], missingMaterialValueP=value, missingMaterialCostP=cost,
             costP=q["costP"] + cost, materialAllocation=allocation, materialPricing=pricing)


def quote(db, player, facility, kind, key, count, materials=None, batches=None):
    from app.postgres_game_workshop import quote as basic

    data = player["data"]
    if kind == "repair":
        require(not materials and not batches, "INVALID_RECIPE", "수리에는 재료를 지정할 수 없습니다.")
        q, _ = basic(db, player["id"], kind, key, count)
        q["instanceId"] = key
    else:
        spec = recipes(kind).get(key)
        require(spec and (kind != "craft" or count == 1), "INVALID_RECIPE", "제작 품목과 수량을 확인하세요.")
        if kind == "material":
            policy = policies()["material-recipes"]["policy"]
            fee = max(policy["minimumFeeP"], (spec["valueP"] * policy["feePercentOfReferencePrice"] + 99) // 100)
            q = dict(kind=kind, quantity=count, targetId=key, outputId=key, definition=spec,
                     costP=fee*count, durationSeconds=spec["craftSeconds"]*count)
        else:
            q, _ = basic(db, player["id"], kind, key, count)
        q.update(select(data, kind, key, spec, count, materials, batches))
        q.update(unitCostP=q["costP"]//count, unitDurationSeconds=q["durationSeconds"]//count,
                 definitionId=key, selectedMaterials=q["requiredMaterials"])
        if kind == "craft":
            definition = deepcopy(spec)
            metrics = q["productionResult"]["performance"]
            definition["maxDurability"] = metrics["maximum_durability_value"]
            definition["statBonus"].update(attackFlat=metrics["attack_flat_bonus"], defenseFlat=metrics["defense_flat_bonus"])
            q["definition"] = definition
        price(q, data)
    q.update(format="city-workshop-1", facilityId=facility)
    q.pop("inputs", None)
    token = sha256(json.dumps([player["id"], q], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return q, token


def consume(data, q):
    for item in q.get("materialAllocation", []):
        if item["consumedQuantity"]:
            key = item["materialId"]
            debit(data, group(key), key, item["consumedQuantity"])
    for requested in q.get("requestedBatches", []):
        stock = data["productionBatches"]
        batch = next(b for b in stock if b["batchId"] == requested["batchId"])
        batch["quantity"] -= requested["quantity"]
        if not batch["quantity"]:
            stock.remove(batch)


def deliver(data, cid, q):
    batch = dict(batchId=cid, originContractId=cid, recipeId=q["recipeId"], recipeVersion=q["recipeVersion"],
                 quantity=q["quantity"], productionResult=q["productionResult"], materialOrigins=q["materialOrigins"])
    data.setdefault("productionBatches", []).append(batch)
