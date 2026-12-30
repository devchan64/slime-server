"""행동한 유닛의 착용 기록만 수집한다. 전투 완료와 같은 트랜잭션에서 개체 소유권을 대조한다."""
from psycopg.types.json import Jsonb

from app.domain import world_channels
from app.domain.battle_stats import EQUIPMENT, SLOTS
from app.postgres_game_inventory import INSTANCE_ID, DEFINITION_ID, STATE_VERSION, ROW_ID

USAGE = "worldEquipmentActions"
REVIEW = "needsReview"
ITEMS = "items"
SLOT = "slot"
DEFINITION = "definition_id"
EQUIPPED = "equipped_slot"
VERSION = "state_version"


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


def preview(db, player, selected):
    """현재 보유분과 완료 전투를 대조한다. 미리보기는 개체를 예약하거나 승계를 확정하지 않는다."""
    from app.domain import inheritance
    from app.postgres_game_inventory import catalog

    data, pid = player["data"], player["id"]
    rows = db.execute("""
        SELECT battle_id,completed_at,used_items,needs_review FROM game.world_equipment_use
        WHERE world_id=%s AND season_id=%s AND player_id=%s ORDER BY completed_at,battle_id""",
        (data[world_channels.WORLD], data[world_channels.SEASON], pid)).fetchall()
    equipment = db.execute("""
        SELECT e.* FROM game.equipment_instances e
        WHERE e.owner_player_id=%s AND e.retired_at IS NULL AND NOT EXISTS (
            SELECT 1 FROM game.world_equipment_transfers t WHERE t.instance_id=e.id)
        ORDER BY e.id""", (pid,)).fetchall()
    return inheritance.compare(equipment, rows, catalog()["craft"], selected)
