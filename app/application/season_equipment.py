"""행동한 유닛의 착용 기록만 수집한다. 전투 완료와 같은 트랜잭션에서 개체 소유권을 대조한다."""
from psycopg.types.json import Jsonb

from app.domain import inheritance, world_channels, world_season
from app.channel_jobs import database_time
from app.domain.season_goals import Goal
from app.domain.battle_stats import EQUIPMENT, SLOTS
from app.postgres_game_inventory import INSTANCE_ID, DEFINITION_ID, STATE_VERSION, ROW_ID

from app import rule_codes
from app.repositories.choice_outages import effective_window
from app.rule_errors import require
from app.domain.equipment_slots import ITEM_SLOT, compatible_slots
from app.postgres_game_inventory import bag, equipment_weight, catalog, entry, KNOWN_WEIGHT
from app.postgres_game_tactics import equipment_ap_summary, EFFECTIVE_MAX_AP

CAPACITY = "capacityG"
SNAPSHOT = "definition_snapshot"
DURABILITY = "current_durability"
ITEM_VERSION = "definition_version"
CRAFT = "craft"
WEIGHT = "selectedWeightG"

USAGE = "worldEquipmentActions"
REVIEW = "needsReview"
ITEMS = "items"
SLOT = "slot"
DEFINITION = "definition_id"
EQUIPPED = "equipped_slot"
VERSION = "state_version"
CANDIDATES = "candidates"
UNDER_REVIEW = "usageUnderReview"
TRANSFERRED = "transferred"


def capture(battle, pid, hero):
    """내구도 차감 이전의 첫 사용 버전을 보존한다. 장비 사본 누락은 빈 장착과 구분한다."""
    log = battle.setdefault(USAGE, {}).setdefault(pid, dict(items={}, needsReview=False))
    equipment = hero.get(EQUIPMENT)
    slots = equipment.get(SLOTS) if isinstance(equipment, dict) else None
    if not isinstance(slots, dict):
        log[REVIEW] = True
        return
    seen = set()
    for slot, item in slots.items():
        if item is None:
            continue
        iid = item.get(INSTANCE_ID) if isinstance(item, dict) else None
        if (not isinstance(iid, str) or not iid or iid in seen or not item.get(DEFINITION_ID)
                or type(item.get(STATE_VERSION)) is not int or item[STATE_VERSION] < 1):
            log[REVIEW] = True
            continue
        seen.add(iid)
        log[ITEMS].setdefault(iid, dict(instanceId=iid, definitionId=item[DEFINITION_ID],
                                       slot=slot, stateVersion=item[STATE_VERSION]))


def complete(db, player, battle, now):
    """검증되지 않은 개체는 자동 승인하지 않는다. 대여 동료와 다른 참가자의 장비는 읽지 않는다."""
    pid, data = player["id"], player["data"]
    log = battle.get(USAGE, {}).get(pid)
    items = log[ITEMS] if log else {}
    review = not log or log[REVIEW]
    rows = db.execute("""
        SELECT id, definition_id, equipped_slot, state_version FROM game.equipment_instances
        WHERE owner_player_id=%s AND retired_at IS NULL AND equipped_slot IS NOT NULL
        ORDER BY id FOR UPDATE""", (pid,)).fetchall()
    if len(rows) != len(items):
        review = True
    for row in rows:
        recorded = items.get(row[ROW_ID])
        if (not recorded or recorded[DEFINITION_ID] != row[DEFINITION]
                or recorded[SLOT] != row[EQUIPPED] or recorded[STATE_VERSION] > row[VERSION]):
            review = True
    db.execute("""
        INSERT INTO game.world_equipment_use
          (world_id,season_id,player_id,battle_id,completed_at,used_items,needs_review)
        VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (data[world_channels.WORLD], data[world_channels.SEASON], pid, battle["id"], now,
         Jsonb(list(items.values())), review))


def current_items(db, player, selected, *, freeze=False):
    """현재 보유분과 완료 전투를 대조한다. 미리보기는 개체를 예약하거나 승계를 확정하지 않는다."""
    from app.postgres_game_inventory import catalog

    data, pid = player["data"], player["id"]
    rows = db.execute("""
        SELECT battle_id,completed_at,used_items,needs_review FROM game.world_equipment_use
        WHERE world_id=%s AND season_id=%s AND player_id=%s ORDER BY completed_at,battle_id""",
        (data[world_channels.WORLD], data[world_channels.SEASON], pid)).fetchall()
    surveys = db.execute("""
        SELECT request_id::text AS survey_id,completed_at,map_id,track_id,instance_id,definition_id,
               equipped_slot,state_version FROM game.world_tool_use
        WHERE world_id=%s AND season_id=%s AND player_id=%s""",
        (data[world_channels.WORLD], data[world_channels.SEASON], pid)).fetchall()
    for survey in surveys:
        tool = dict(instanceId=survey["instance_id"], definitionId=survey[DEFINITION],
                    slot=survey[EQUIPPED], stateVersion=survey[VERSION])
        rows.append(dict(survey_id=survey[inheritance.SURVEY], completed_at=survey[inheritance.COMPLETED],
                         map_id=survey["map_id"], track_id=survey["track_id"], used_items=[tool], needs_review=False))
    rows.sort(key=inheritance.usage_order)
    query = """
        SELECT e.*, EXISTS (SELECT 1 FROM game.world_equipment_transfers t
                             WHERE t.instance_id=e.id) AS transferred
        FROM game.equipment_instances e
        WHERE e.owner_player_id=%s AND e.retired_at IS NULL
        ORDER BY e.id"""
    if freeze:
        query += " FOR UPDATE OF e NOWAIT"
    equipment = db.execute(query, (pid,)).fetchall()
    eligible = [row for row in equipment if not row[TRANSFERRED]]
    result = inheritance.compare(eligible, rows, catalog()["craft"], selected)
    # 승리 근거가 있지만 장비 원장이 없으면 무장하지 않았다고 단정할 수 없다.
    if db.execute("""
        SELECT 1 FROM game.world_season_evidence e
        WHERE e.world_id=%s AND e.season_id=%s AND e.player_id=%s AND e.goal=%s
          AND NOT EXISTS (SELECT 1 FROM game.world_equipment_use u WHERE
              (u.world_id,u.season_id,u.player_id,u.battle_id)=(e.world_id,e.season_id,e.player_id,e.source_id))
        LIMIT 1""", (data[world_channels.WORLD], data[world_channels.SEASON], pid, Goal.VICTORIES.value)).fetchone():
        result[UNDER_REVIEW] = True
    return result, equipment, rows


def freeze_candidates(db, owner, player, now):
    """계정 지급과 같은 트랜잭션에서 원천 장비·사용 근거와 공개 후보를 별도로 보존한다."""
    data = player["data"]
    result, equipment, records = current_items(db, player, [], freeze=True)
    db.execute('''
        INSERT INTO game.world_equipment_snapshots
          (world_id,season_id,owner_id,player_id,frozen_at,candidates,usage_under_review,equipment,usage_records)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
        (data[world_channels.WORLD], data[world_channels.SEASON], owner, player["id"], now,
         Jsonb(result[CANDIDATES]), result[UNDER_REVIEW], Jsonb(equipment), Jsonb(records)))


def preview(db, player, selected, *, now=None):
    """시즌 마감 이후에는 정산 중인 목록을 빈 후보로 확정하지 않는다."""
    data = player["data"]
    pending = data.get(world_season.INHERITANCE)
    if pending:
        pending = effective_window(db, player["id"], data)
        if pending is None:
            return dict(settlementPending=True, choiceSuspended=True)
    now = database_time(db) if now is None else now
    # 연장된 선택권도 마감한 시즌에서 행사할 수 없다. 다음 시즌으로 이관될 때까지 기다린다.
    if pending and not world_season.active(data, now):
        return dict(settlementPending=True)
    if not pending and now < world_season.schedule(data)["endsAt"]:
        result, _, _ = current_items(db, player, selected)
        return dict(result, frozenAt=None, settlementPending=False)
    snapshot = db.execute('''
        SELECT f.frozen_at,r.resolved_at,coalesce(r.candidates,f.candidates) AS candidates,
               f.usage_under_review AND r.resolved_at IS NULL AS usage_under_review
        FROM game.world_equipment_snapshots f LEFT JOIN game.world_equipment_reviews r
          USING(world_id,season_id,player_id)
        WHERE f.world_id=%s AND f.season_id=%s AND f.player_id=%s''',
        (data[world_channels.WORLD], pending[world_season.SOURCE] if pending else data[world_channels.SEASON],
         player["id"])).fetchone()
    if not snapshot:
        return dict(settlementPending=True)
    expired = bool(pending and pending.get(world_season.RECOVERY) and now >= pending[world_season.DEADLINE])
    result = inheritance.selection([] if expired else snapshot[CANDIDATES], snapshot["usage_under_review"], selected)
    if snapshot["resolved_at"] is not None:
        result.update(usageRecoveredAt=snapshot["resolved_at"])
    if pending:
        result.update(choiceExpired=expired or pending.get(world_season.LOST, False),
                      choiceEndsAt=pending.get(world_season.DEADLINE, world_season.schedule(data)["endsAt"]),
                      recovery=pending.get(world_season.RECOVERY, False))
        result.update(loadout_preview(db, player, selected, result))
    return dict(result, frozenAt=snapshot["frozen_at"], settlementPending=False)


def frozen_items(db, player):
    data = player["data"]
    source = data[world_season.INHERITANCE][world_season.SOURCE]
    row = db.execute("""SELECT equipment FROM game.world_equipment_snapshots
                        WHERE world_id=%s AND season_id=%s AND player_id=%s""",
                     (data[world_channels.WORLD], source, player["id"])).fetchone()
    require(row, rule_codes.INVALID_STATE, "승계 기록을 확인 중입니다.")
    return {item["id"]:item for item in row[EQUIPMENT]}


def loadout_preview(db, player, selected, result):
    """같은 슬롯을 다투는 조합은 일괄 착용 AP를 표시하지 않는다. 가방 수령은 별도로 판단한다."""
    items = frozen_items(db, player)
    data = player["data"]
    rules = catalog()
    slots = {}
    for candidate in result[CANDIDATES]:
        iid = candidate[INSTANCE_ID]
        item = items[iid]
        spec = item[SNAPSHOT]
        current = rules[CRAFT].get(item[DEFINITION])
        if not current or current.get("version") != item[ITEM_VERSION]:
            candidate["status"] = inheritance.HOLD
            if iid in selected:
                raise ValueError("현재 장비 정의와 일치하지 않습니다.")
        targets = compatible_slots(spec.get(ITEM_SLOT))
        candidate.update(canEquip=bool(targets and item[DURABILITY] > 0 and candidate["status"] == inheritance.CANDIDATE),
                         statBonus=spec.get("statBonus", {}))
        if iid in selected and candidate["canEquip"]:
            slot = next((slot for slot in targets if slot not in slots), None)
            if slot:
                slots[slot] = entry(item)
    summary = bag(data, True)
    fits = summary[KNOWN_WEIGHT] + equipment_weight(db, player["id"]) + result[WEIGHT] <= summary[CAPACITY]
    ap = equipment_ap_summary(data,slots,rules)[EFFECTIVE_MAX_AP] if len(slots)==len(selected) else None
    return dict(fitsBag=fits, maxAp=ap, sourceSeasonId=data[world_season.INHERITANCE][world_season.SOURCE],
                targetSeasonId=data[world_channels.SEASON])
