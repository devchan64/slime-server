"""계정 소포 조회·수령과 만료 처리."""
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from psycopg.types.json import Jsonb

from app.account_ownership import account_owner
from app.channel_jobs import database_time
from app.db import connect
from app.longsword_identifiers import project_longsword_identifiers
from app.postgres_game_achievements import project_retired_attachments
from app.postgres_game_economy import cards, names
from app.postgres_game_encounter import publish
from app.postgres_game_inventory import catalog, history
from app.postgres_game_items import Version
from app.postgres_game_players import access_token, lock_roster, snapshot
from app.rule_errors import require

router = APIRouter()
Token = Annotated[str, Depends(access_token)]
STOCK = {"material": "materials", "collection": "materials", "consumable": "consumables",
         "refined_material": "refinedMaterials"}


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
    if category == "skill_card":
        return cards().get(key)
    if category == "equipment":
        return catalog()["craft"].get(key)
    return catalog().get(STOCK.get(category), {}).get(key)


def label(item):
    spec = definition(item)
    return names(spec) if spec else None


def grant(db, player, parcel, item, now):
    data = player["data"]
    if item.get("kind") == "money":
        amount = item.get("amountP")
        require(type(amount) is int and amount > 0, "INVALID_STATE", "소포 금액을 확인하세요.")
        data["coins"] += amount
        return
    if item.get("kind") == "costume":
        from app.postgres_game_costumes import receive
        return receive(db, player, parcel, item["costumeId"], now)
    spec = definition(item)
    quantity = item.get("quantity")
    require(item.get("kind") == "item" and spec and type(quantity) is int and quantity > 0,
            "INVALID_STATE", "첨부 품목과 수량을 확인하세요.")
    key, category = item["itemId"], item["category"]
    if category in STOCK:
        stock = data.setdefault(STOCK[category], {})
        stock[key] = stock.get(key, 0) + quantity
    elif category == "skill_card":
        owned = data.setdefault("skillCards", {})
        require(quantity == 1 and key not in owned and spec["grantsSkill"] not in data["skills"],
                "INVALID_STATE", "중복 카드가 있어 소포를 보존합니다.")
        owned[key] = dict(source="event", sourceId=parcel, acquiredAt=now, definitionSnapshot=spec)
    else:
        for index in range(quantity):
            source = f"parcel:{parcel}:{key}:{index}"
            row = db.execute("""INSERT INTO game.equipment_instances
                (id,owner_player_id,definition_id,definition_version,definition_snapshot,current_durability,
                 max_durability,created_at,origin_contract_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (str(uuid4()), player["id"], key, spec["version"], Jsonb(spec), spec["maxDurability"],
                 spec["maxDurability"], now, source)).fetchone()
            history(db, row, "ACQUIRED", source, now)


@router.get("/v1/game/parcels/notice")
@router.get("/v1/accounts/me/parcels/notice")
@router.get("/v2/accounts/me/parcels/notice")
def notice(token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        now = database_time(db)
        row = db.execute("""SELECT count(*) AS n FROM game.system_parcels WHERE owner_id=%s
            AND status='STORED' AND expires_at>%s""", (account_owner(db, player["id"]), now)).fetchone()
        return dict(playerId=player["id"], pendingCount=row["n"], serverTime=now)


@router.get("/v1/accounts/me/parcels")
@router.get("/v2/accounts/me/parcels")
def mailbox(token: Token, after: UUID | None = None, includeNames: bool = False):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        owner, now = account_owner(db, player["id"]), database_time(db)
        lower = (float("-inf"), "")
        if after:
            cursor = db.execute("SELECT sent_at FROM game.system_parcels WHERE owner_id=%s AND id=%s",
                                (owner, str(after))).fetchone()
            require(cursor, "NOT_FOUND", "소포 목록 기준을 확인하세요.", 404)
            lower = cursor["sent_at"], str(after)
        rows = db.execute("""SELECT id,attachments,sent_at,expires_at FROM game.system_parcels
            WHERE owner_id=%s AND status='STORED' AND expires_at>%s AND (sent_at,id)>(%s,%s)
            ORDER BY sent_at,id LIMIT 101""", (owner, now, *lower)).fetchall()
        entries = []
        for row in rows[:100]:
            items = project_retired_attachments(project_longsword_identifiers(row["attachments"]))
            entry = dict(parcelId=row["id"], attachments=items, sentAt=row["sent_at"], expiresAt=row["expires_at"])
            if includeNames:
                entry["attachmentNames"] = [label(item) for item in items]
            entries.append(entry)
        return dict(serverTime=now, playerVersion=player["data"]["version"], entries=entries,
                    nextCursor=rows[99]["id"] if len(rows) > 100 else None)


@router.post("/v1/accounts/me/parcels/{parcel}/claim")
@router.post("/v2/accounts/me/parcels/{parcel}/claim")
def claim(parcel: UUID, body: Version, token: Token):
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        owner = account_owner(db, player["id"])
        row = db.execute("SELECT * FROM game.system_parcels WHERE owner_id=%s AND id=%s FOR UPDATE",
                         (owner, str(parcel))).fetchone()
        require(row, "NOT_FOUND", "수령할 소포를 찾을 수 없습니다.", 404)
        now = database_time(db)
        receipt = row["claim_receipt"]
        if row["status"] == "CLAIMED":
            require(receipt, "INVALID_STATE", "수령 기록을 확인하세요.")
        else:
            require(not player["active"] and row["status"] == "STORED" and row["expires_at"] > now,
                    "INVALID_STATE", "소포 수령 상태를 확인하세요.")
            require(body.expectedVersion == player["data"]["version"], "STATE_CHANGED", "소포 목록을 갱신하세요.")
            items = project_retired_attachments(project_longsword_identifiers(row["attachments"]))
            require(items, "INVALID_STATE", "첨부가 없습니다.")
            for item in items:
                grant(db, player, str(parcel), item, now)
            receipt = dict(parcelId=str(parcel), playerId=player["id"], storage="ACCOUNT",
                           facilityId="account-storage", claimedAt=now, attachments=items)
            db.execute("""UPDATE game.system_parcels SET status='CLAIMED',claimed_at=%s,claim_receipt=%s
                WHERE id=%s""", (now, Jsonb(receipt), str(parcel)))
            publish(db, session, player, now)
        return dict(receipt=receipt, state=snapshot(db, session, player))


@router.get("/v1/game/guilds/{facility}/parcels")
def legacy_list(facility: str, token: Token, after: UUID | None = None, includeNames: bool = False):
    return mailbox(token, after, includeNames)


@router.post("/v1/game/guilds/{facility}/parcels/{parcel}/claim")
def legacy_claim(facility: str, parcel: UUID, body: Version, token: Token):
    return claim(parcel, body, token)
