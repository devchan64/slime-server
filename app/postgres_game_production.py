"""도시 공방의 품질 계산, 부족 재료 견적, 배치 소비와 생산 이력."""
from app.domain import world_gear
from app.domain import raw_stock, story_regions
from app.workshop_water import WATER_MATERIAL_ID
from app.domain import item_codes
from app.production_catalog import (
    PRODUCTION_RESULT, PRODUCT_ID, USAGE,
    policies as policies,
    recipes as recipes,
)
from app import rule_codes
from copy import deepcopy
from fractions import Fraction

from slime_engine.costs import scale_amount_up
from slime_engine.production import MaterialScore, QualitySlot, production_quality

from app.hunt_drops import MATERIAL_ID

from app.postgres_game_inventory import catalog, debit
from app.rule_errors import require


BATCH_ID = "batchId"
BATCHES = "productionBatches"
INVENTORY_SOURCE = "inventory_material"
BATCH_SOURCE = "production_batch"
SOURCE = "source"
MATERIAL = item_codes.MATERIAL
QUANTITY = "quantity"
QUALITY = "quality"
ALLOWED_MATERIALS = "allowedMaterialIds"
REFINED_MATERIALS = item_codes.REFINED_STOCK
GRADE = "grade"
GRADE_SCORES = "gradeScores"
CONTRIBUTION_WEIGHT = "contributionWeight"
LEVEL_POLICY = "level-policy"
SECOND_LEVEL_THRESHOLD = "secondLevelThreshold"
PERFORMANCE = "performance"
ITEMS = "items"
LEVELS = "levels"
VERSION = "version"
REQUESTED_BATCHES = "requestedBatches"
NUMERATOR = "numerator"
DENOMINATOR = "denominator"


def family(key):
    return sorted({o["materialId"] for entry in catalog()["collections"].values()
                   if key in {v["materialId"] for v in entry["outputs"].values()} for o in entry["outputs"].values()})


def slots(kind, key, spec):
    if kind == item_codes.MATERIAL:
        return spec["version"], [dict(materialId=spec["defaultMaterialId"], quantity=spec["requiredQuantity"],
            source="refined_material", contributionWeight=spec["contributionWeight"],
            allowedMaterialIds=spec["allowedMaterialIds"])]
    table = "equipment-material-recipes" if kind == item_codes.CRAFT else "consumable-batch-recipes"
    custom = policies()[table]["items"].get(key)
    if custom:
        return custom["version"], custom["slots"]
    result = []
    for part in spec["recipe"]:
        item = part["materialId"]
        refined = item in catalog()["refinedMaterials"]
        weight = 1 if kind == item_codes.CRAFT else spec.get("productionQualityWeights", {}).get(item, 0)
        result.append(dict(part, source="refined_material" if refined else INVENTORY_SOURCE,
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
        if part["source"] == BATCH_SOURCE:
            batches.append(dict(materialId=default, requiredQuantity=part["quantity"],
                nameTranslations=names(recipes("material")[default]), choices=[
                    dict(batchId=b["batchId"], ownedQuantity=b["quantity"], itemLevel=b["productionResult"]["itemLevel"])
                    for b in data.get("productionBatches", []) if b["productionResult"]["productId"] == default]))
            continue
        slot = dict(slotId=default, requiredQuantity=part["quantity"], defaultMaterialId=default, choices=[])
        if part["source"] == INVENTORY_SOURCE:
            slot["source"] = part["source"]
        for item in part.get("allowedMaterialIds", [default]):
            record = catalog()[group(item)][item]
            slot["choices"].append(dict(materialId=item, grade=record.get("grade"),
                nameTranslations=names(record), ownedQuantity=raw_stock.available(data, item, group(item))))
        choices.append(slot)
    entry = dict(id=key, name=spec["name"], englishName=spec["englishName"])
    if batches:
        entry.update(batchSlots=batches, materialSlots=choices)
    elif len(choices) == 1:
        entry["materialSelection"] = choices[0]
    elif key in world_gear.PRODUCTS or spec.get("productionQualityWeights") or (
        story_regions.is_world_player(data) and any(slot["defaultMaterialId"] == WATER_MATERIAL_ID for slot in choices)
    ):
        entry["materialSlots"] = choices
    return entry


def inputs(values, key):
    result = {getattr(v, key): v.quantity for v in values or []}
    require(len(result) == len(values or []), rule_codes.INVALID_RECIPE, "중복된 재료 선택입니다.")
    return result


def _batch_scores(item, chosen, stock, origins) -> list[MaterialScore]:
    """견적용 선택 목록에서만 배치를 꺼낸다. 출처는 요청 순서와 무관하게 배치 ID 순으로 남긴다."""
    scores = []
    for batch_id in sorted(chosen):
        batch = stock.get(batch_id)
        if not batch or batch[PRODUCTION_RESULT][PRODUCT_ID] != item:
            continue
        amount = chosen.pop(batch_id)
        result = batch[PRODUCTION_RESULT]
        require(amount <= batch[QUANTITY] and result[USAGE] == MATERIAL,
                rule_codes.INVALID_RECIPE, "사용 가능한 중간재 배치를 선택하세요.")
        quality = result[QUALITY]
        scores.append(MaterialScore(amount, Fraction(quality[NUMERATOR], quality[DENOMINATOR])))
        origins.append(dict(materialId=item, quantity=amount, sourceBatchId=batch_id))
    return scores


def _inventory_scores(part, total, selection, policy, needed, origins) -> list[MaterialScore]:
    """선택을 생략한 경우에만 기본 재료를 채운다. 명시적으로 선택한 재료는 한 슬롯에만 배정한다."""
    default = part[MATERIAL_ID]
    scores = []
    for item in part.get(ALLOWED_MATERIALS, [default]):
        if selection is None:
            amount = total if item == default else 0
        else:
            amount = selection.pop(item, 0)
        if not amount:
            continue
        grade = catalog()[REFINED_MATERIALS].get(item, {}).get(GRADE)
        scores.append(MaterialScore(amount, policy[GRADE_SCORES][grade] if grade else 1))
        needed.append(dict(materialId=item, quantity=amount))
        origins.append(dict(materialId=item, quantity=amount, sourceBatchId=None))
    return scores


def _production_result(key: str, quality: Fraction, policy: dict) -> dict:
    threshold = policy[SECOND_LEVEL_THRESHOLD]
    level = 2 if quality >= Fraction(threshold[NUMERATOR], threshold[DENOMINATOR]) else 1
    perf = policies()[PERFORMANCE][ITEMS][key]
    return dict(
        productId=key, usage=perf[USAGE], itemLevel=level,
        levelPolicyVersion=policy[VERSION], performanceVersion=perf[VERSION],
        quality=dict(numerator=quality.numerator, denominator=quality.denominator),
        performance=perf[LEVELS][str(level)],
    )


def select(data, kind, key, spec, count, materials, batches):
    """재료 배정과 품질을 견적에 고정한다. 선택 검증이 실패해도 보유 재고는 바뀌지 않는다."""
    version, parts = slots(kind, key, spec)
    selection = inputs(materials, MATERIAL_ID) if materials else None
    chosen = inputs(batches, BATCH_ID)
    stock = {batch[BATCH_ID]: batch for batch in data.get(BATCHES, [])}
    policy = policies()[LEVEL_POLICY]
    quality_slots = []
    needed, origins = [], []
    for part in parts:
        total = part[QUANTITY] * count
        if part[SOURCE] == BATCH_SOURCE:
            scores = _batch_scores(part[MATERIAL_ID], chosen, stock, origins)
        else:
            scores = _inventory_scores(part, total, selection, policy, needed, origins)
        require(sum(score.quantity for score in scores) == total,
                rule_codes.INVALID_RECIPE, "레시피의 재료와 수량을 확인하세요.")
        quality_slots.append(QualitySlot(part[CONTRIBUTION_WEIGHT], scores))

    require(not selection and not chosen, rule_codes.INVALID_RECIPE, "레시피에 없는 재료입니다.")
    result = dict(recipeId=key, recipeVersion=version, requiredMaterials=needed, materialOrigins=origins)
    if batches:
        result[REQUESTED_BATCHES] = [batch.model_dump() for batch in batches]
    quality = production_quality(quality_slots)
    if quality is not None:
        result[PRODUCTION_RESULT] = _production_result(key, quality, policy)
    return result


def price(q, data):
    guild = policies()["guild-material-prices"]
    refined = policies()["refined-material-prices"]
    pricing = dict(policies()["crafting-material-substitution"], guildPriceVersion=guild["version"])
    value, allocation = 0, []
    for part in q["requiredMaterials"]:
        key = part["materialId"]
        owned = raw_stock.available(data, key, group(key))
        used = min(part["quantity"], owned)
        missing = part["quantity"] - used
        # 접수도 견적을 다시 계산하므로 예약·보호 변경 후에는 결제 전에 중단된다.
        if key == WATER_MATERIAL_ID and q["kind"] == item_codes.CONSUMABLE and story_regions.is_world_player(data):
            require(not missing, rule_codes.INSUFFICIENT_ITEMS,
                    "사용 가능한 정제수가 부족합니다. 이슬온 공방에서 따로 구매하세요.")
        if key in refined["prices"]:
            pricing["refinedPriceVersion"] = refined["version"]
            unit = refined["prices"][key]
        else:
            unit = guild["prices"][key]
        allocation.append(dict(part, ownedQuantity=owned, consumedQuantity=used, missingQuantity=missing, unitPriceP=unit))
        value += unit * missing
    # 제작 수수료와 달리 부족 재료의 가치를 모두 합친 뒤 한 번만 올린다.
    cost = scale_amount_up(value, numerator=pricing[NUMERATOR], denominator=pricing[DENOMINATOR])
    q.update(baseCostP=q["costP"], missingMaterialValueP=value, missingMaterialCostP=cost,
             costP=q["costP"] + cost, materialAllocation=allocation, materialPricing=pricing)


def quote(db, player, facility, kind, key, count, materials=None, batches=None):
    from app.workshop_quotes import CITY_FORMAT, VALUE, quote as basic, quote_token, unit_fee

    data = player["data"]
    if kind == item_codes.REPAIR:
        require(not materials and not batches, rule_codes.INVALID_RECIPE, "수리에는 재료를 지정할 수 없습니다.")
        q, _ = basic(db, player["id"], kind, key, count)
        q["instanceId"] = key
    else:
        spec = recipes(kind).get(key)
        require(spec and (kind != item_codes.CRAFT or count == 1), rule_codes.INVALID_RECIPE, "제작 품목과 수량을 확인하세요.")
        if kind == item_codes.MATERIAL:
            policy = policies()["material-recipes"]["policy"]
            fee = unit_fee(spec[VALUE], policy)
            q = dict(kind=kind, quantity=count, targetId=key, outputId=key, definition=spec,
                     costP=fee*count, durationSeconds=spec["craftSeconds"]*count)
        else:
            q, _ = basic(db, player["id"], kind, key, count, world=story_regions.is_world_player(data))
        q.update(select(data, kind, key, spec, count, materials, batches))
        q.update(unitCostP=q["costP"]//count, unitDurationSeconds=q["durationSeconds"]//count,
                 definitionId=key, selectedMaterials=q["requiredMaterials"])
        if kind == item_codes.CRAFT:
            definition = deepcopy(spec)
            metrics = q["productionResult"]["performance"]
            definition["maxDurability"] = metrics["maximum_durability_value"]
            definition["statBonus"].update(attackFlat=metrics["attack_flat_bonus"], defenseFlat=metrics["defense_flat_bonus"])
            q["definition"] = definition
        price(q, data)
    q.update(format=CITY_FORMAT, facilityId=facility)
    q.pop("inputs", None)
    return q, quote_token(player["id"], q)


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
