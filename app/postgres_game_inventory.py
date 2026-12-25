"""기존 플레이어의 수량형 가방, 장비 개체와 전투용 장착 사본."""

import secrets
from functools import lru_cache
from uuid import uuid4

import yaml
from psycopg.types.json import Jsonb

from app.content_release import collect
from app.rule_errors import require
from slime_core.health_precision import read_health_hundredths, write_health_hundredths
from slime_core.player_precision import read_attribute_hundredths


MAIN_HAND = "main_hand"
INSTANCE_ID = "instanceId"
STATE_VERSION = "stateVersion"
WEAPON_REVIEW = "WEAPON_REVIEW_REQUIRED"
WEAPON_GUIDANCE = "주무기와 장착 기록이 일치하지 않습니다. 관리자에게 장비 이력 대조를 요청하세요."


@lru_cache(maxsize=1)
def catalog():
    files = collect()

    def read(path):
        return yaml.safe_load(files["ledger/items/" + path])["data"]

    def entries(folder, index, group):
        refs = read(folder + "/" + index)["includes"][group]
        return {key: read(folder + "/" + path) for key, path in refs.items()}

    collections = entries("refining", "catalog.yaml", "collections")
    refined = {
        output["materialId"]: dict(output, grade=grade)
        for item in collections.values()
        for grade, output in item["outputs"].items()
    }
    items = entries("equipment", "index.yaml", "items")
    for key in read("equipment/index.yaml")["closedSupplyItemIds"]:
        items.pop(key, None)
    goods = entries("consumables", "index.yaml", "consumables")
    raw = entries("materials", "index.yaml", "materials")
    for item in [*items.values(), *goods.values()]:
        for part in item["recipe"]:
            key = part["materialId"]
            if key not in raw and key not in refined:
                raise ValueError(f"등록되지 않은 제작 재료 {key}")
    return {
        "materials": raw,
        "refinedMaterials": refined,
        "consumables": goods,
        "craft": items,
        "collections": collections,
        "refining": read("refining/policy.yaml"),
        "citySizes": read("refining/cities.yaml"),
        "refiningVersion": read("refining/catalog.yaml")["version"],
        "craftPolicy": read("equipment/craft.yaml"),
        "consumablePolicy": read("consumables/craft-policy.yaml"),
        "repair": read("equipment/repair.yaml"),
        "wear": read("equipment/wear.yaml"),
        "legacyWeights": {(r["definitionId"],r["definitionVersion"]):r["weightG"] for r in read("equipment/legacy-weights.yaml")["entries"]},
        "actionPoints": read("equipment/action-points.yaml"),
        "firstAid": yaml.safe_load(files["ledger/skills/first-aid.yaml"])["data"],
        "skillIndex": yaml.safe_load(files["ledger/skills/index.yaml"])["data"],
        "actions": yaml.safe_load(files["ledger/skills/actions.yaml"])["data"]["actions"],
    }


def bag(data, include_refining=False):
    entries = []
    weight = unknown = 0
    for group in ("materials", "refinedMaterials", "consumables"):
        if group == "refinedMaterials" and not include_refining:
            continue
        for key, count in sorted(data.get(group, {}).items()):
            if not count:
                continue
            spec = catalog()[group].get(key, {})
            if "weightG" not in spec:
                unknown += count
            weight += count * spec.get("weightG", 0)
            kind = {
                "materials": "material",
                "refinedMaterials": "refined_material",
                "consumables": "consumable",
            }[group]
            if include_refining and "monster_drop" in spec.get("sources", []):
                kind = "collection"
            name = spec.get("name", key)
            item = {
                "id": key,
                "kind": kind,
                "quantity": count,
                "name": name,
                "weightG": spec.get("weightG"),
                "nameTranslations": {"ko": name, "en": spec.get("englishName", name)},
                "description": spec.get("description", ""),
            }
            if group == "refinedMaterials":
                item.update(grade=spec.get("grade"), processingStage="processed")
            elif group == "materials":
                item["processingStage"] = spec.get("processingStage")
            else:
                set_action(item, spec)
            entries.append(item)
    for batch in data.get("productionBatches", []):
        from app.postgres_game_production import recipes
        result = batch["productionResult"]
        group = result["usage"]
        if group not in ("material", "consumable"):
            continue
        key = result["productId"]
        spec = recipes(group)[key]
        item = dict(id="production-batch:" + batch["batchId"], batchId=batch["batchId"],
                    definitionId=key, kind=group, quantity=batch["quantity"], name=spec["name"],
                    nameTranslations=dict(ko=spec["name"], en=spec["englishName"]),
                    description=spec.get("description", "후속 제작에 사용하는 중간재입니다."),
                    weightG=spec["weightG"], itemLevel=result["itemLevel"],
                    performanceVersion=result["performanceVersion"])
        weight += item["weightG"] * item["quantity"]
        if group == "consumable":
            set_action(item, spec, result["performance"])
        entries.append(item)
    capacity = None
    if data.get("attributes", {}).get("body"):
        capacity = 20000 + (read_attribute_hundredths(data, "body") - 100) * 5000 // 100
    return {"items": entries, "knownWeightG": weight, "unknownWeightQuantity": unknown, "capacityG": capacity}


def debit(data, group, key, count):
    stock = data.get(group, {})
    require(count > 0 and stock.get(key, 0) >= count, "INSUFFICIENT_ITEMS", "재료 또는 소모품이 부족합니다.")
    stock[key] -= count
    if not stock[key]:
        del stock[key]


def set_action(item, spec, performance=None):
    effect = spec.get("effect")
    if effect == "restore_hp":
        hp = spec["restorationHp"] if performance is None else performance["restoration_hp_value"]
        item["useAction"] = dict(type="RESTORE_HP", restorationHp=hp, consumedOnSuccess=1)
    elif effect in ("place_route_marker", "place_light_marker"):
        seconds = spec["validSeconds"] if performance is None else performance["effect_duration_seconds"]
        item["useAction"] = dict(type="PLACE_MARKER", validSeconds=seconds, consumedOnSuccess=1,
                                 markerKind="LIGHT" if effect == "place_light_marker" else "ROUTE")


def consume(data, key, channel, now, rid):
    item = next((i for i in bag(data)["items"] if i["id"] == key and i["kind"] == "consumable"), None)
    require(item and item.get("useAction"), "CONSUMABLE_NOT_USABLE", "사용 가능한 소모품을 선택하세요.")
    action = item["useAction"]
    if action["type"] == "PLACE_MARKER":
        markers = [r for r in data.get("personalMarkers", []) if r["expiresAt"] > now]
        markers.append(dict(id=rid, mapId=channel, kind=action["markerKind"], position=dict(data["position"]),
                            createdAt=now, expiresAt=now + action["validSeconds"]))
        data["personalMarkers"] = markers
    else:
        heal(data, action["restorationHp"])
    if "batchId" in item:
        stock = data["productionBatches"]
        batch = next(b for b in stock if b["batchId"] == item["batchId"])
        batch["quantity"] -= 1
        if not batch["quantity"]:
            stock.remove(batch)
    else:
        debit(data, "consumables", key, 1)


def heal(data, amount):
    maximum = 5 + read_attribute_hundredths(data, "body") * 5 // 100
    health = read_health_hundredths(data)
    require(health < maximum * 100, "HEALTH_ALREADY_FULL", "이미 최대 HP입니다.")
    write_health_hundredths(data, health + 100 * amount, maximum)
    if read_health_hundredths(data) * 2 >= maximum * 100:
        data["healthRecoveryPending"] = False
        data.pop("soloRecoveryAt", None)


def owned(db, pid, iid):
    row = db.execute(
        """SELECT * FROM game.equipment_instances WHERE id=%s
        AND owner_player_id=%s AND retired_at IS NULL FOR UPDATE""",
        (str(iid), pid),
    ).fetchone()
    require(row, "EQUIPMENT_NOT_FOUND", "장비가 없습니다.", 404)
    return row


def entry(row):
    spec = row["definition_snapshot"]
    return {
        "instanceId": row["id"],
        "definitionId": row["definition_id"],
        "definitionVersion": row["definition_version"],
        "stateVersion": row["state_version"],
        "category": spec["category"],
        "weightG": spec["weightG"],
        "currentDurability": row["current_durability"],
        "maxDurability": row["max_durability"],
        "attackFlat": spec["statBonus"]["attackFlat"],
        "defenseFlat": spec["statBonus"]["defenseFlat"],
    }


def display(row):
    spec = row["definition_snapshot"]
    return dict(
        entry(row),
        name=spec["name"],
        slot=spec["slot"],
        equippedSlot=row["equipped_slot"],
        nameTranslations={"ko": spec["name"], "en": spec["englishName"]},
        description=spec["description"],
        statBonus={key: spec["statBonus"][key] for key in ("attackFlat", "defenseFlat")},
        reserved=row["reservation_id"] is not None,
    )


def history(db, row, kind, source, now, before=None):
    db.execute(
        """INSERT INTO game.equipment_history(id,instance_id,owner_player_id,event_kind,source_id,
        state_version,before_state,after_state,wear_actions,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'[]',%s)""",
        (
            str(uuid4()),
            row["id"],
            row["owner_player_id"],
            kind,
            source,
            row["state_version"],
            Jsonb(display(before) if before else {}),
            Jsonb(display(row)),
            now,
        ),
    )


def change(db, row, kind, source, now, **updates):
    values = row | updates
    changed = db.execute(
        """UPDATE game.equipment_instances SET equipped_slot=%s,reservation_id=%s,
        current_durability=%s,max_durability=%s,state_version=state_version+1
        WHERE id=%s AND owner_player_id=%s AND state_version=%s RETURNING *""",
        (
            values["equipped_slot"],
            values["reservation_id"],
            values["current_durability"],
            values["max_durability"],
            row["id"],
            row["owner_player_id"],
            row["state_version"],
        ),
    ).fetchone()
    require(changed, "STATE_CHANGED", "장비가 변경되었습니다.")
    history(db, changed, kind, source, now, row)
    return changed


def refresh(db, player):
    rows = db.execute(
        """SELECT * FROM game.equipment_instances WHERE owner_player_id=%s
                       AND equipped_slot IS NOT NULL AND retired_at IS NULL""",
        (player["id"],),
    ).fetchall()
    player["data"]["equipmentLoadout"] = {"version": 1, "slots": {r["equipped_slot"]: entry(r) for r in rows}}


def equip(db, player, body, now):
    pid = player["id"]
    target = owned(db, pid, body.instanceId) if body.instanceId else None
    if target:
        require(
            target["state_version"] == body.expectedInstanceVersion
            and not target["reservation_id"]
            and target["equipped_slot"] is None
            and target["current_durability"] > 0
            and target["definition_snapshot"]["slot"] == body.slot,
            "INVALID_EQUIPMENT",
            "장비 상태와 슬롯을 확인하세요.",
        )
    current = db.execute(
        """SELECT * FROM game.equipment_instances WHERE owner_player_id=%s AND equipped_slot=%s
                          FOR UPDATE""",
        (pid, body.slot),
    ).fetchone()
    require(current or target, "EMPTY_SLOT", "장착된 장비가 없습니다.")
    if current:
        change(db, current, "UNEQUIPPED", str(body.requestId), now, equipped_slot=None)
    if target:
        change(db, target, "EQUIPPED", str(body.requestId), now, equipped_slot=body.slot)
    refresh(db, player)


def locked_weapon(db, pid, weapon, battle):
    """소유자별 장착 칸은 유일하다. 참조 하나만 빠졌고 나머지 사본 전체가 일치할 때만 마모한다."""
    if INSTANCE_ID in weapon and STATE_VERSION in weapon:
        row = owned(db, pid, weapon[INSTANCE_ID])
        require(row["state_version"] == weapon[STATE_VERSION] and row["equipped_slot"] == MAIN_HAND,
                "STATE_CHANGED", "무기 상태를 확인하세요.")
        return row

    require(INSTANCE_ID in weapon or STATE_VERSION in weapon, WEAPON_REVIEW, WEAPON_GUIDANCE)
    row = db.execute("""SELECT * FROM game.equipment_instances WHERE owner_player_id=%s
        AND equipped_slot=%s AND retired_at IS NULL AND reservation_id IS NULL FOR UPDATE""",
        (pid, MAIN_HAND)).fetchone()
    require(row and isinstance(row.get("definition_snapshot"), dict)
            and row["definition_snapshot"].get("slot") == MAIN_HAND, WEAPON_REVIEW, WEAPON_GUIDANCE)
    try:
        expected = entry(row)
        hero = next((unit for unit in battle.get("units", []) if unit["id"] == pid), None)
        equipped = hero["equipment"]["slots"][MAIN_HAND] if hero else {}
    except (KeyError, TypeError):
        require(False, WEAPON_REVIEW, WEAPON_GUIDANCE)
    require(isinstance(equipped, dict) and all(expected.get(k) == v for k, v in equipped.items()),
            WEAPON_REVIEW, WEAPON_GUIDANCE)
    expected.pop(INSTANCE_ID if INSTANCE_ID not in weapon else STATE_VERSION)
    require(weapon == expected and all(type(weapon[k]) is type(v) for k, v in expected.items()),
            WEAPON_REVIEW, WEAPON_GUIDANCE)
    return row


def wear_weapon(db, player, battle, now):
    weapon = player["data"].get("equipmentLoadout", {}).get("slots", {}).get(MAIN_HAND)
    if weapon is None:
        return
    require(isinstance(weapon, dict) and type(weapon.get("currentDurability")) is int,
            WEAPON_REVIEW, WEAPON_GUIDANCE)
    if not weapon["currentDurability"]:
        return
    policy = battle.get("equipmentWearPolicy")
    if not policy:
        return
    roll = secrets.randbelow(10000)
    if roll >= policy["chanceBasisPoints"]:
        return
    row = locked_weapon(db, player["id"], weapon, battle)
    worn = db.execute("""UPDATE game.equipment_instances
        SET current_durability=greatest(0,current_durability-%s),state_version=state_version+1
        WHERE id=%s AND owner_player_id=%s AND state_version=%s RETURNING *""",
        (policy["loss"], row["id"], player["id"], row["state_version"])).fetchone()
    require(worn, "STATE_CHANGED", "무기 상태를 확인하세요.")
    history(db, worn, "WORN", battle["id"], now, row)
    refresh(db, player)
    return worn["current_durability"] == 0
