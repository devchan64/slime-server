"""장비와 공방·길드 처리 결과 조회. 연결과 커밋은 호출자가 관리한다."""

from app import postgres_game_city as city
from app import postgres_game_workshop as workshop
from app import rule_codes
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.domain.player import DATA, VERSION
from app.domain.equipment_slots import ITEM_SLOT, compatible_slots
from app.repositories.players import PLAYER_ID
from app.postgres_game_documents import permit_summary
from app.postgres_game_inventory import (
    CRAFT_RESULT, INSTANCE_ID, ROW_ID, bag, catalog, display, owned, summarize_bag_weight,
)
from app.postgres_game_tactics import equipment_ap_summary
from app.rule_errors import require
from app.production_catalog import PRODUCTION_RESULT


# 이전에 수령한 장비는 원래 제작 계약과 개체가 모두 일치할 때만 레벨을 보완한다.
EQUIPMENT_SELECT = f"""
    SELECT item.*, craft.quote->'{PRODUCTION_RESULT}' AS {CRAFT_RESULT}
    FROM game.equipment_instances AS item
    LEFT JOIN game.equipment_craft_contracts AS craft
      ON craft.id = item.origin_contract_id AND craft.instance_id = item.id
      AND craft.owner_player_id = item.owner_player_id AND craft.definition_id = item.definition_id
      AND craft.claimed_at IS NOT NULL
    WHERE item.owner_player_id=%s AND item.retired_at IS NULL
"""
EQUIPMENT_PAGE_SIZE = 50
EQUIPMENT_PAGE = EQUIPMENT_SELECT + f" AND item.id>%s ORDER BY item.id LIMIT {EQUIPMENT_PAGE_SIZE + 1}"
EQUIPPED_SLOT_COLUMN = "equipped_slot"
TOTAL_WEIGHT = "total"
EQUIPPED_ITEMS = EQUIPMENT_SELECT + " AND item.equipped_slot IS NOT NULL"
EQUIPPED_SLOT = "equippedSlot"


def loadout_previews(data: dict, slots: dict, items: list[dict]) -> dict:
    """현재 페이지의 후보를 전체 장착 목록에 하나씩 교체해 본다. 원본 슬롯은 유지한다."""
    rules = catalog()
    equip = {}
    accessories = {}
    for item in items:
        if item[EQUIPPED_SLOT] is not None:
            continue
        targets = compatible_slots(item[ITEM_SLOT])
        if len(targets) == 1:
            equip[item[INSTANCE_ID]] = equipment_ap_summary(data, {**slots, targets[0]: item}, rules)
        elif targets:
            # 교체되는 장비마다 무게가 달라 네 칸의 결과를 각각 계산한다.
            accessories[item[INSTANCE_ID]] = {
                slot: equipment_ap_summary(data, {**slots, slot: item}, rules) for slot in targets
            }
    unequip = {}
    for slot in slots:
        remaining = slots.copy()
        del remaining[slot]
        unequip[slot] = equipment_ap_summary(data, remaining, rules)
    return dict(actionPoints=equipment_ap_summary(data, slots, rules),
                equipActionPoints=equip, accessoryActionPoints=accessories, unequipActionPoints=unequip)


def equipment_page(rows: list[dict]) -> tuple[list[dict], str | None]:
    """추가 한 행은 다음 페이지의 존재만 알려준다. 커서는 마지막으로 표시한 장비를 가리킨다."""
    visible_rows = rows[:EQUIPMENT_PAGE_SIZE]
    next_cursor = visible_rows[-1][ROW_ID] if len(rows) > EQUIPMENT_PAGE_SIZE else None
    return [display(row) for row in visible_rows], next_cursor


def equipment(db, token, after, includeRefining):
    """목록만 페이지로 나누고 장착 비교와 무게는 전체 보유 장비 기준으로 계산한다."""
    _, player, _ = lock_roster(db, token)
    rows = db.execute(EQUIPMENT_PAGE, (player[PLAYER_ID], str(after) if after else "")).fetchall()
    slots = db.execute(EQUIPPED_ITEMS, (player[PLAYER_ID],))
    weight = db.execute(
        """SELECT coalesce(sum((definition_snapshot->>'weightG')::bigint),0) AS total
                          FROM game.equipment_instances WHERE owner_player_id=%s AND retired_at IS NULL""",
        (player[PLAYER_ID],),
    ).fetchone()[TOTAL_WEIGHT]
    from app.runtime_fields import runtime_fields

    now = database_time(db)
    permits = permit_summary(player, runtime_fields(), now)
    summary = summarize_bag_weight(bag(player[DATA], includeRefining), permits, equipment_grams=weight)
    items, next_cursor = equipment_page(rows)
    equipped = {row[EQUIPPED_SLOT_COLUMN]: display(row) for row in slots}
    return {
        **loadout_previews(player[DATA], equipped, items),
        "items": items,
        "slots": equipped,
        "nextCursor": next_cursor,
        "serverTime": now,
        "travelerPermitSummary": permits,
        "playerVersion": player[DATA].get(VERSION),
        "bag": summary,
        "knownEquipmentWeightG": weight,
    }


HISTORY_PAGE_SIZE = 50
HISTORY_VERSION = "stateVersion"
HISTORY_KIND = "eventKind"
HISTORY_TIME = "createdAt"
HISTORY_FIELDS = ("stateVersion", "currentDurability", "maxDurability", "equippedSlot", "reserved")
BEFORE_STATE = "before_state"
AFTER_STATE = "after_state"
SOURCE_ID = "source_id"


def history_snapshot(snapshot, owner):
    """최초 획득 전 상태는 비어 있다. 보유자 본인의 내구도와 장착 필드만 내보낸다."""
    if not snapshot:
        return None
    return dict(ownerPlayerId=owner, **{key: snapshot[key] for key in HISTORY_FIELDS})


def equipment_history(db, instance_id, token, before=None):
    """기존 events를 유지하고 현재 클라이언트가 읽는 상세 이력을 같은 페이지에서 제공한다."""
    _, player, _ = lock_roster(db, token)
    owner = player[PLAYER_ID]
    item = owned(db, owner, instance_id)
    rows = db.execute(
        """SELECT id,source_id,before_state,after_state,event_kind AS "eventKind",
                  state_version AS "stateVersion",created_at AS "createdAt"
        FROM game.equipment_history WHERE owner_player_id=%s AND instance_id=%s
        AND (%s::bigint IS NULL OR state_version < %s)
        ORDER BY state_version DESC LIMIT %s""",
        (owner, item[ROW_ID], before, before, HISTORY_PAGE_SIZE + 1),
    ).fetchall()
    page = rows[:HISTORY_PAGE_SIZE]
    cursor = page[-1][HISTORY_VERSION] if len(rows) > HISTORY_PAGE_SIZE else None
    events = [dict(eventKind=row[HISTORY_KIND], stateVersion=row[HISTORY_VERSION],
                   createdAt=row[HISTORY_TIME]) for row in page]
    items = [
        dict(recordId=row[ROW_ID], sourceId=row[SOURCE_ID], kind=row[HISTORY_KIND],
             createdAt=row[HISTORY_TIME], before=history_snapshot(row[BEFORE_STATE], owner),
             after=history_snapshot(row[AFTER_STATE], owner))
        for row in page
    ]
    return dict(instanceId=item[ROW_ID], events=events, items=items, nextBefore=cursor)


def refining_result(db, rid, token):
    _, player, _ = lock_roster(db, token)
    row = db.execute(
        """SELECT * FROM game.refining_contracts WHERE owner_player_id=%s
        AND request_id=%s AND facility_id<>%s""",
        (player["id"], str(rid), workshop.FACILITY),
    ).fetchone()
    require(row, rule_codes.WORKSHOP_RESULT_NOT_FOUND, "정제 계약을 찾을 수 없습니다.", 404)
    require(
        row["claimed_at"] is not None or city.verified_refining(db, row), workshop.REVIEW, workshop.GUIDANCE
    )
    return dict(city.receipt(row), requestId=str(rid), claimedAt=row["claimed_at"])


def city_result(db, rid, kind, token):
    _, player, _ = lock_roster(db, token)
    table = workshop.TABLES[kind]
    row = db.execute(
        f"""SELECT * FROM game.{table} WHERE owner_player_id=%s AND request_id=%s
        AND facility_id<>%s""",
        (player["id"], str(rid), workshop.FACILITY),
    ).fetchone()
    require(row, rule_codes.WORKSHOP_RESULT_NOT_FOUND, "공방 계약을 찾을 수 없습니다.", 404)
    q = row["quote"] if row["claimed_at"] is not None else workshop.verified_quote(db, row, kind)
    require(q, workshop.REVIEW, workshop.GUIDANCE)
    materials = q.get(
        "requiredMaterials", q.get("selectedMaterials", q.get("definitionSnapshot", {}).get("recipe", []))
    )
    return dict(
        requestId=str(rid),
        kind=kind,
        contractId=row["id"],
        facilityId=row["facility_id"],
        targetId=row.get("definition_id", row.get("instance_id")),
        expectedInstanceVersion=row.get("requested_version"),
        costP=q["costP"],
        materials=materials,
        batches=q.get("requestedBatches", []),
        quantity=q.get("quantity", 1),
        startedAt=row["started_at"],
        readyAt=row["ready_at"],
        claimedAt=row["claimed_at"],
    )


def guild_result(db, rid, token):
    _, player, _ = lock_roster(db, token)
    row = db.execute(
        "SELECT receipt FROM game.guild_material_sales WHERE owner_player_id=%s AND request_id=%s",
        (player["id"], str(rid)),
    ).fetchone()
    require(row, rule_codes.GUILD_SALE_NOT_FOUND, "판매 결과를 찾을 수 없습니다.", 404)
    return row["receipt"]
