"""기존 플레이어의 수량형 가방, 장비 개체와 전투용 장착 사본."""
from app.domain import world_gear
from app.domain import raw_stock, story_regions
from app.domain import item_codes
from app.domain.equipment_slots import ITEM_SLOT, LOADOUT_SLOTS, compatible_slots
from app.item_catalog import (
    catalog as catalog,
)
from app.production_catalog import crafted_equipment_level, equipment_level_fields
from app.stock import debit as debit
from app.combat_stats import DURABILITY, LOADOUT, SLOTS, SKILLS, LONGSWORD_TECHNIQUE
from app.domain.player import DATA
from app.domain.battle_stats import BODY, MAIN_HAND as MAIN_HAND, WEAR_LOSS, WEAR_POLICY, roll_weapon_wear
from app.domain.vitality import PENDING, SOLO_RECOVERY_AT, player_health, reached_recovery_threshold
from app import rule_codes

import secrets
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.rule_errors import require
from app.domain.health_precision import write_health_hundredths
from slime_engine.health import HP_SCALE, HealthState
from app.domain.player_precision import ATTRIBUTES, ATTRIBUTE_POINT_FRACTION_SCALE, read_attribute_hundredths
from slime_engine.costs import attribute_limit


RESTORE_HP = "restore_hp"
PLACE_LIGHT_MARKER = "place_light_marker"
PLACE_MARKER = "PLACE_MARKER"
LIGHT_MARKER = "LIGHT"
ROUTE_MARKER = "ROUTE"
RESTORATION_HP = "restorationHp"
BASE_CAPACITY_GRAMS = 20_000
GRAMS_PER_BODY_POINT = 5_000
WEIGHT_GRAMS = "weightG"
KNOWN_WEIGHT = "knownWeightG"
UNKNOWN_WEIGHT_QUANTITY = "unknownWeightQuantity"
PERMIT_RECORDS = "records"
DEFINITION_ID = "definitionId"
DEFINITION_VERSION = "definitionVersion"
WORN_EVENT = "WORN"
CRAFT_RESULT = "craft_result"
ROW_ID = "id"
ROW_VERSION = "state_version"
ROW_DURABILITY = "current_durability"
INSTANCE_ID = "instanceId"
STATE_VERSION = "stateVersion"
WEAPON_REVIEW = "WEAPON_REVIEW_REQUIRED"
WEAPON_GUIDANCE = "주무기와 장착 기록이 일치하지 않습니다. 관리자에게 장비 이력 대조를 요청하세요."


TOTAL_WEIGHT = "total"


def equipment_weight(db, pid):
    return db.execute(
        """SELECT coalesce(sum((definition_snapshot->>'weightG')::bigint),0) AS total
                          FROM game.equipment_instances WHERE owner_player_id=%s AND retired_at IS NULL""",
        (pid,),
    ).fetchone()[TOTAL_WEIGHT]


def bag(data, include_refining=False):
    entries = []
    weight = unknown = 0
    for group in ("materials", "refinedMaterials", "consumables"):
        if group == item_codes.REFINED_STOCK and not include_refining:
            continue
        for key, count in sorted(data.get(group, {}).items()):
            if not count:
                continue
            spec = catalog()[group].get(key, {})
            if WEIGHT_GRAMS not in spec:
                unknown += count
            weight += count * spec.get(WEIGHT_GRAMS, 0)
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
                "weightG": spec.get(WEIGHT_GRAMS),
                "nameTranslations": {"ko": name, "en": spec.get("englishName", name)},
                "description": spec.get("description", ""),
            }
            if group == item_codes.REFINED_STOCK:
                item.update(grade=spec.get("grade"), processingStage="processed")
            elif group == item_codes.RAW_STOCK:
                item["processingStage"] = spec.get("processingStage")
                if data.get(story_regions.OPEN_WORLD):
                    item.update(rawBatches=raw_stock.batches(data, key),
                                availableQuantity=raw_stock.available(data, key))
            else:
                set_action(item, spec)
            entries.append(item)
    for batch in data.get("productionBatches", []):
        from app.production_catalog import recipes
        result = batch["productionResult"]
        group = result["usage"]
        if group not in (item_codes.MATERIAL, item_codes.CONSUMABLE):
            continue
        key = result["productId"]
        spec = recipes(group)[key]
        item = dict(id="production-batch:" + batch["batchId"], batchId=batch["batchId"],
                    definitionId=key, kind=group, quantity=batch["quantity"], name=spec["name"],
                    nameTranslations=dict(ko=spec["name"], en=spec["englishName"]),
                    description=spec.get("description", "후속 제작에 사용하는 중간재입니다."),
                    weightG=spec[WEIGHT_GRAMS], itemLevel=result["itemLevel"],
                    performanceVersion=result["performanceVersion"])
        weight += item[WEIGHT_GRAMS] * item["quantity"]
        if group == item_codes.CONSUMABLE:
            set_action(item, spec, result["performance"])
        entries.append(item)
    capacity = None
    if data.get(ATTRIBUTES, {}).get(BODY):
        # 신체 1점부터 기본 용량을 제공하고 초과분에만 추가 용량을 적용한다.
        extra_body = read_attribute_hundredths(data, BODY) - ATTRIBUTE_POINT_FRACTION_SCALE
        capacity = attribute_limit(
            extra_body, base=BASE_CAPACITY_GRAMS, gain_per_point=GRAMS_PER_BODY_POINT,
            units_per_point=ATTRIBUTE_POINT_FRACTION_SCALE,
        )
    return {"items": entries, KNOWN_WEIGHT: weight, UNKNOWN_WEIGHT_QUANTITY: unknown, "capacityG": capacity}


def summarize_bag_weight(summary: dict, permits: dict, *, equipment_grams: int = 0) -> dict:
    """통행증은 무게 미상 수량에만 더한다. 장비 무게는 전체 장비를 조회한 화면에서만 전달한다."""
    return {
        **summary,
        KNOWN_WEIGHT: summary[KNOWN_WEIGHT] + equipment_grams,
        UNKNOWN_WEIGHT_QUANTITY: summary[UNKNOWN_WEIGHT_QUANTITY] + len(permits[PERMIT_RECORDS]),
    }


def set_action(item, spec, performance=None):
    effect = spec.get("effect")
    if effect == RESTORE_HP:
        hp = spec[RESTORATION_HP] if performance is None else performance["restoration_hp_value"]
        item["useAction"] = dict(type="RESTORE_HP", restorationHp=hp, consumedOnSuccess=1)
    elif effect in ("place_route_marker", "place_light_marker"):
        seconds = spec["validSeconds"] if performance is None else performance["effect_duration_seconds"]
        item["useAction"] = dict(type=PLACE_MARKER, validSeconds=seconds, consumedOnSuccess=1,
                                 markerKind=LIGHT_MARKER if effect == PLACE_LIGHT_MARKER else ROUTE_MARKER)


def consume(data, key, channel, now, rid, *, field=None):
    item = next((i for i in bag(data)["items"] if i["id"] == key and i["kind"] == item_codes.CONSUMABLE), None)
    require(item and item.get("useAction"), rule_codes.CONSUMABLE_NOT_USABLE, "사용 가능한 소모품을 선택하세요.")
    action = item["useAction"]
    definition = item.get(world_gear.DEFINITION_ID, key)
    if definition in world_gear.PRODUCTS:
        require(story_regions.is_world_player(data), rule_codes.CONSUMABLE_NOT_USABLE, "오픈월드에서 사용하세요.")
    if action["type"] == PLACE_MARKER:
        markers = [r for r in data.get("personalMarkers", []) if r["expiresAt"] > now]
        markers.append(dict(id=rid, mapId=channel, kind=action["markerKind"], position=dict(data["position"]),
                            createdAt=now, expiresAt=now + action["validSeconds"]))
        if definition == world_gear.MONSTER_INCENSE:
            require(field and not field.get(world_gear.TOWN), rule_codes.CONSUMABLE_NOT_USABLE, "유인향은 야외에 설치하세요.")
            markers[-1][world_gear.DEFINITION_ID] = definition
        data[world_gear.PERSONAL_MARKERS] = markers
    else:
        heal(data, action[RESTORATION_HP])
    if "batchId" in item:
        stock = data["productionBatches"]
        batch = next(b for b in stock if b["batchId"] == item["batchId"])
        batch["quantity"] -= 1
        if not batch["quantity"]:
            stock.remove(batch)
    else:
        debit(data, "consumables", key, 1)


def require_healing_room(data: dict) -> HealthState:
    """소모품을 차감하기 전에 최대 HP 도달 여부를 검사한다."""
    health = player_health(data)
    require(not health.full, rule_codes.HEALTH_ALREADY_FULL, "이미 최대 HP입니다.")
    return health


def apply_healing(data: dict, health: HealthState, amount: int) -> None:
    """같은 명령에서 확인한 실제 HP에 정수 회복량을 더한다. 절반 이상이면 패배 회복 대기를 끝낸다."""
    restored = health.current_hundredths + HP_SCALE * amount
    write_health_hundredths(data, restored, health.maximum_hp)
    if reached_recovery_threshold(data, health.maximum_hp):
        data[PENDING] = False
        data.pop(SOLO_RECOVERY_AT, None)


def heal(data: dict, amount: int) -> None:
    health = require_healing_room(data)
    apply_healing(data, health, amount)


def owned(db, pid, iid):
    row = db.execute(
        """SELECT * FROM game.equipment_instances WHERE id=%s
        AND owner_player_id=%s AND retired_at IS NULL FOR UPDATE""",
        (str(iid), pid),
    ).fetchone()
    require(row, rule_codes.EQUIPMENT_NOT_FOUND, "장비가 없습니다.", 404)
    return row


def entry(row):
    spec = row["definition_snapshot"]
    return {
        "instanceId": row["id"],
        "definitionId": row["definition_id"],
        "definitionVersion": row["definition_version"],
        "stateVersion": row["state_version"],
        "category": spec["category"],
        "weightG": spec[WEIGHT_GRAMS],
        "currentDurability": row["current_durability"],
        "maxDurability": row["max_durability"],
        "attackFlat": spec["statBonus"]["attackFlat"],
        "defenseFlat": spec["statBonus"]["defenseFlat"],
    }


def display(row):
    spec = row["definition_snapshot"]
    level = equipment_level_fields(spec)
    if not level:
        level = crafted_equipment_level(row.get(CRAFT_RESULT), row["definition_id"])
    return dict(
        entry(row),
        **level,
        name=spec["name"],
        slot=spec[ITEM_SLOT],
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
    require(changed, rule_codes.STATE_CHANGED, "장비가 변경되었습니다.")
    history(db, changed, kind, source, now, row)
    return changed


STARTER_SOURCE = "starter-longsword:"
ORIGIN_CONTRACT = "origin_contract_id"


def refresh(db, player):
    rows = db.execute(
        """SELECT * FROM game.equipment_instances WHERE owner_player_id=%s
                       AND equipped_slot IS NOT NULL AND retired_at IS NULL""",
        (player["id"],),
    ).fetchall()
    player["data"]["equipmentLoadout"] = {"version": 1, "slots": {r["equipped_slot"]: entry(r) for r in rows}}


def equip(db, player, body, now):
    require(body.slot in LOADOUT_SLOTS, rule_codes.INVALID_EQUIPMENT, "장착 위치를 확인하세요.")
    pid = player["id"]
    target = owned(db, pid, body.instanceId) if body.instanceId else None
    if target:
        if target[ORIGIN_CONTRACT] == STARTER_SOURCE + str(pid):
            require(LONGSWORD_TECHNIQUE in player[DATA][SKILLS], rule_codes.INVALID_EQUIPMENT,
                    "첫 호위에서 길바람을 배우면 연습용 롱소드를 장착할 수 있습니다.")
        require(
            target["state_version"] == body.expectedInstanceVersion
            and not target["reservation_id"]
            and target["equipped_slot"] is None
            and target["current_durability"] > 0
            and body.slot in compatible_slots(target["definition_snapshot"][ITEM_SLOT]),
            rule_codes.INVALID_EQUIPMENT,
            "장비 상태와 슬롯을 확인하세요.",
        )
    current = db.execute(
        """SELECT * FROM game.equipment_instances WHERE owner_player_id=%s AND equipped_slot=%s
                          FOR UPDATE""",
        (pid, body.slot),
    ).fetchone()
    require(current or target, rule_codes.EMPTY_SLOT, "장착된 장비가 없습니다.")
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
                rule_codes.STATE_CHANGED, "무기 상태를 확인하세요.")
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
    """당첨된 경우에만 무기를 잠근다. 내구도·이력·장착 상태는 호출자의 트랜잭션에서 함께 갱신한다."""
    weapon = player[DATA].get(LOADOUT, {}).get(SLOTS, {}).get(MAIN_HAND)
    if weapon is None:
        return
    require(isinstance(weapon, dict) and type(weapon.get(DURABILITY)) is int,
            WEAPON_REVIEW, WEAPON_GUIDANCE)
    if not weapon[DURABILITY]:
        return
    policy = battle.get(WEAR_POLICY)
    if not policy:
        return
    if not roll_weapon_wear(policy, secrets.randbelow):
        return
    row = locked_weapon(db, player[ROW_ID], weapon, battle)
    worn = db.execute("""UPDATE game.equipment_instances
        SET current_durability=greatest(0,current_durability-%s),state_version=state_version+1
        WHERE id=%s AND owner_player_id=%s AND state_version=%s RETURNING *""",
        (policy[WEAR_LOSS], row[ROW_ID], player[ROW_ID], row[ROW_VERSION])).fetchone()
    require(worn, rule_codes.STATE_CHANGED, "무기 상태를 확인하세요.")
    history(db, worn, WORN_EVENT, battle[ROW_ID], now, row)
    refresh(db, player)
    return worn[ROW_DURABILITY] == 0
