"""계정 소포의 첨부 지급과 만료 처리."""

from app.domain import item_codes
from uuid import uuid4

from psycopg.types.json import Jsonb

from app import rule_codes
from app.account_ownership import account_owner
from app.application.player_events import publish
from app.application.player_view import snapshot
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.db import connect
from app.longsword_identifiers import project_longsword_identifiers
from app.postgres_game_achievements import project_retired_attachments
from app.item_catalog import cards
from app.postgres_game_economy import names
from app.postgres_game_inventory import catalog, history
from app.rule_errors import require
from app.domain import game_states
from app.domain.rewards import COINS, apply_currency_reward

MONEY_ATTACHMENT = "money"
COSTUME_ATTACHMENT = "costume"
ITEM_ATTACHMENT = "item"
CLAIMED = "CLAIMED"
STORED = "STORED"
STOCK = {
    item_codes.MATERIAL: item_codes.RAW_STOCK,
    "collection": item_codes.RAW_STOCK,
    item_codes.CONSUMABLE: "consumables",
    "refined_material": item_codes.REFINED_STOCK,
}


def expire(db):
    return db.execute("""WITH expired AS (
        SELECT id FROM game.system_parcels WHERE status='STORED'
        AND expires_at<=extract(epoch FROM statement_timestamp()) ORDER BY expires_at,id
        LIMIT 100 FOR UPDATE SKIP LOCKED)
        UPDATE game.system_parcels AS parcel SET status='EXPIRED',attachments='[]'::jsonb
        FROM expired WHERE parcel.id=expired.id""").rowcount


def definition(item):
    key = item.get("itemId")
    category = item.get("category")
    if category == item_codes.SKILL_CARD:
        return cards().get(key)
    if category == item_codes.EQUIPMENT:
        return catalog()["craft"].get(key)
    return catalog().get(STOCK.get(category), {}).get(key)


def label(item):
    spec = definition(item)
    return names(spec) if spec else None


def grant(db, player, parcel, item, now):
    data = player["data"]
    if item.get("kind") == MONEY_ATTACHMENT:
        amount = item.get("amountP")
        require(type(amount) is int and amount > 0, rule_codes.INVALID_STATE, "소포 금액을 확인하세요.")
        data[COINS] = apply_currency_reward(data[COINS], amount)
        return
    if item.get("kind") == COSTUME_ATTACHMENT:
        from app.application.costumes import receive

        return receive(db, player, parcel, item["costumeId"], now)
    spec = definition(item)
    quantity = item.get("quantity")
    require(
        item.get("kind") == ITEM_ATTACHMENT and spec and type(quantity) is int and quantity > 0,
        rule_codes.INVALID_STATE,
        "첨부 품목과 수량을 확인하세요.",
    )
    key, category = item["itemId"], item["category"]
    if category in STOCK:
        stock = data.setdefault(STOCK[category], {})
        stock[key] = stock.get(key, 0) + quantity
    elif category == item_codes.SKILL_CARD:
        owned = data.setdefault("skillCards", {})
        require(
            quantity == 1 and key not in owned and spec["grantsSkill"] not in data["skills"],
            rule_codes.INVALID_STATE,
            "중복 카드가 있어 소포를 보존합니다.",
        )
        owned[key] = dict(source="event", sourceId=parcel, acquiredAt=now, definitionSnapshot=spec)
    else:
        for index in range(quantity):
            source = f"parcel:{parcel}:{key}:{index}"
            row = db.execute(
                """INSERT INTO game.equipment_instances
                (id,owner_player_id,definition_id,definition_version,definition_snapshot,current_durability,
                 max_durability,created_at,origin_contract_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (
                    str(uuid4()),
                    player["id"],
                    key,
                    spec["version"],
                    Jsonb(spec),
                    spec["maxDurability"],
                    spec["maxDurability"],
                    now,
                    source,
                ),
            ).fetchone()
            history(db, row, game_states.ITEM_ACQUIRED, source, now)


def claim_parcel(parcel, expected_version, token):
    """재수령은 원 영수증과 현재 상태를 반환한다. 최초 수령만 첨부를 지급한다."""
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        owner = account_owner(db, player["id"])
        row = db.execute(
            "SELECT * FROM game.system_parcels WHERE owner_id=%s AND id=%s FOR UPDATE", (owner, str(parcel))
        ).fetchone()
        require(row, rule_codes.NOT_FOUND, "수령할 소포를 찾을 수 없습니다.", 404)
        now = database_time(db)
        receipt = row["claim_receipt"]
        if row["status"] == CLAIMED:
            require(receipt, rule_codes.INVALID_STATE, "수령 기록을 확인하세요.")
        else:
            require(
                not player["active"] and row["status"] == STORED and row["expires_at"] > now,
                rule_codes.INVALID_STATE,
                "소포 수령 상태를 확인하세요.",
            )
            require(
                expected_version == player["data"]["version"],
                rule_codes.STATE_CHANGED,
                "소포 목록을 갱신하세요.",
            )
            items = project_retired_attachments(project_longsword_identifiers(row["attachments"]))
            require(items, rule_codes.INVALID_STATE, "첨부가 없습니다.")
            for item in items:
                grant(db, player, str(parcel), item, now)
            receipt = dict(
                parcelId=str(parcel),
                playerId=player["id"],
                storage=game_states.ACCOUNT_STORAGE,
                facilityId="account-storage",
                claimedAt=now,
                attachments=items,
            )
            db.execute(
                """UPDATE game.system_parcels SET status='CLAIMED',claimed_at=%s,claim_receipt=%s
                WHERE id=%s""",
                (now, Jsonb(receipt), str(parcel)),
            )
            publish(db, session, player, now)
        return dict(receipt=receipt, state=snapshot(db, session, player))
