"""플레이어 버전, 명령 영수증, 인벤토리와 계약 변경을 함께 커밋한다."""

from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.postgres_game_documents import permit_summary
from app import postgres_game_city as city
from app import postgres_game_economy as economy
from app import postgres_game_production as production
from app import postgres_game_workshop as workshop
from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game_inventory import bag, catalog, consume, display, equip, owned
from app.postgres_game_players import access_token, lock_roster, snapshot
from app.rule_errors import require

router = APIRouter(prefix="/v1/game")
account_router = APIRouter()
SHOP = "/workshops/" + workshop.FACILITY
Kind = Literal["craft", "consumable", "repair"]
Grade = Literal["low", "medium", "high"]
Token = Annotated[str, Depends(access_token)]


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedVersion: int = Field(ge=0, strict=True)


class Command(Version):
    requestId: UUID


class Loadout(Command):
    slot: Literal["main_hand", "off_hand", "body", "back", "feet", "tool"]
    instanceId: UUID | None
    expectedInstanceVersion: int | None = Field(strict=True, ge=1)

    @model_validator(mode="after")
    def paired(self):
        if (self.instanceId is None) != (self.expectedInstanceVersion is None):
            raise ValueError("장비 ID와 버전을 함께 지정하세요.")
        return self


class Use(Command):
    itemId: str = Field(min_length=1, max_length=80)


class Order(Command):
    quantity: int = Field(default=1, strict=True, ge=1, le=1000)
    quoteToken: str = Field(pattern=r"^[0-9a-f]{64}$")


class Refine(Order):
    collectionId: str = Field(min_length=1, max_length=100)
    grade: Grade


class Craft(Order):
    kind: Kind
    targetId: str = Field(min_length=1, max_length=100)
    expectedInstanceVersion: int | None = Field(default=None, strict=True, ge=1)


class Claim(Version):
    kind: Kind


def command_digest(body, operation, rid, facility=None, card=None):
    prefix = (facility + ":" if facility else "") + (card + ":" if card else "")
    return sha256((prefix + operation + ":" + rid + ":" + body.model_dump_json()).encode()).hexdigest()


def execute(token, body, operation, cid=None, facility=None, fields=None, card=None):
    rid = str(body.requestId) if cid is None else workshop.CLAIM_PREFIX + str(cid)
    digest = command_digest(body, operation, rid, facility, card)
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        pid, data = player["id"], player["data"]
        old = db.execute(
            "SELECT hash,result FROM game.commands WHERE player=%s AND request_id=%s", (pid, rid)
        ).fetchone()
        if old:
            require(old["hash"] == digest, "IDEMPOTENCY_CONFLICT", "다른 요청에 사용한 ID입니다.")
            return old["result"]
        require(data.get("version") == body.expectedVersion, "STALE_STATE", "플레이어 버전을 확인하세요.")
        require(
            not player["active"] and data.get("mode") == "FIELD" and not data.get("battleId"),
            "INVALID_STATE",
            "기존 서버 접속을 종료한 필드 캐릭터가 필요합니다.",
        )
        state = snapshot(db, session, player)
        require(state["channelStatus"] == "OPEN", "WORLD_UNAVAILABLE", "채널 상태를 확인하세요.")
        now = database_time(db)
        result = {}
        if facility:
            service = "guild" if operation in ("material_sale", "citizenship") else "workshop"
            if operation == "buy_card":
                service = "bookshop"
            city.visit(db, fields, player, facility, service)
            data["lastUserActivityAt"] = now
        if operation in ("buy_card", "use_card"):
            result = economy.card_command(db, player, body, card, facility, now)
            data["lastUserActivityAt"] = now
        elif operation == "material_sale":
            result = economy.sell(db, player, facility, body, now, digest)
        elif operation == "citizenship":
            result = economy.purchase(db, player, facility, body)
        elif facility and operation == workshop.REFINE:
            result = city.create_refining(db, player, facility, body, now)
        elif facility and operation == "claim_refined":
            result = city.claim_refining(db, player, facility, cid, now)
        elif operation == "loadout":
            equip(db, player, body, now)
        elif operation == "consume":
            consume(data, body.itemId, player["channel"], now, rid)
        elif cid is not None:
            result = workshop.claim(db, player, getattr(body, "kind", "refining"), str(cid), now, facility or workshop.FACILITY)
        else:
            result = workshop.create(db, player, body, now, facility or workshop.FACILITY)
        data["version"] += 1
        player["head"] += 1
        db.execute("UPDATE game.players SET data=%s,head=head+1 WHERE id=%s", (Jsonb(data), pid))
        if facility or card:
            result = dict(receipt=result)
        result["state"] = snapshot(db, session, player)
        result.update(ok=True, requestId=rid, version=data["version"], cursor=player["head"])
        db.execute(
            "INSERT INTO game.commands(player,request_id,hash,result,created) VALUES (%s,%s,%s,%s,%s)",
            (pid, rid, digest, Jsonb(result), now),
        )
        event = dict(result["state"], stream="field-1")
        db.execute(
            "INSERT INTO game.events(player,epoch,seq,payload,created) VALUES (%s,%s,%s,%s,%s)",
            (pid, player["epoch"], player["head"], Jsonb(event), now),
        )
        return result


@router.get("/equipment")
def equipment(token: Token, after: UUID | None = None, includeRefining: bool = False):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        rows = db.execute(
            """SELECT * FROM game.equipment_instances WHERE owner_player_id=%s
            AND retired_at IS NULL AND id>%s ORDER BY id LIMIT 51""",
            (player["id"], str(after) if after else ""),
        ).fetchall()
        slots = db.execute(
            """SELECT * FROM game.equipment_instances WHERE owner_player_id=%s
            AND retired_at IS NULL AND equipped_slot IS NOT NULL""",
            (player["id"],),
        )
        weight = db.execute(
            """SELECT coalesce(sum((definition_snapshot->>'weightG')::bigint),0) AS total
                              FROM game.equipment_instances WHERE owner_player_id=%s AND retired_at IS NULL""",
            (player["id"],),
        ).fetchone()["total"]
        from app.postgres_game_field import runtime_fields
        now = database_time(db)
        permits = permit_summary(player, runtime_fields(), now)
        summary = bag(player["data"], includeRefining)
        summary["knownWeightG"] += weight
        summary["unknownWeightQuantity"] += len(permits["records"])
        return {
            "items": [display(r) for r in rows[:50]],
            "slots": {r["equipped_slot"]: display(r) for r in slots},
            "nextCursor": rows[49]["id"] if len(rows) > 50 else None,
            "serverTime": now,
            "travelerPermitSummary": permits,
            "playerVersion": player["data"].get("version"),
            "bag": summary,
            "knownEquipmentWeightG": weight,
        }


@router.get("/equipment/{instance_id}/history")
def equipment_history(instance_id: UUID, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        item = owned(db, player["id"], instance_id)
        rows = db.execute(
            """SELECT event_kind AS "eventKind",state_version AS "stateVersion",created_at AS "createdAt"
            FROM game.equipment_history WHERE owner_player_id=%s AND instance_id=%s
            ORDER BY state_version DESC LIMIT 50""",
            (player["id"], item["id"]),
        ).fetchall()
        return {"instanceId": item["id"], "events": rows}


@router.post("/equipment/loadout")
def loadout(body: Loadout, token: Token):
    return execute(token, body, "loadout")


@router.post("/consumables/use")
def use(body: Use, token: Token):
    return execute(token, body, "consume")


@router.get(SHOP + "/catalog")
def recipes(token: Token):
    with connect() as db:
        lock_roster(db, token)
        items = catalog()
        return {
            "items": [
                {"kind": kind, "targetId": key, "name": spec["name"], "recipe": spec["recipe"]}
                for kind, group in (("craft", "craft"), ("consumable", "consumables"))
                for key, spec in items[group].items()
                if kind == "craft" or key in items["consumablePolicy"]["itemIds"]
            ]
        }


@router.get(SHOP + "/refining-catalog")
def refining_catalog(token: Token):
    with connect() as db:
        lock_roster(db, token)
        return {"collections": {k: list(v["outputs"]) for k, v in catalog()["collections"].items()}}


def estimate(token, kind, target, quantity, grade=None):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        q, fingerprint = workshop.quote(db, player["id"], kind, target, quantity, grade)
        return {
            "quote": workshop.public_quote(q),
            "quoteToken": fingerprint,
            "playerVersion": player["data"].get("version"),
        }


@router.get(SHOP + "/quote")
def quote(kind: Kind, targetId: str, token: Token, quantity: int = Query(1, ge=1, le=1000)):
    return estimate(token, kind, targetId, quantity)


@router.get(SHOP + "/refining-quote")
def refining_quote(collectionId: str, grade: Grade, token: Token, quantity: int = Query(1, ge=1, le=1000)):
    return estimate(token, "refining", collectionId, quantity, grade)


@router.post(SHOP + "/contracts")
def order(body: Craft, token: Token):
    return execute(token, body, workshop.ORDER)


@router.post(SHOP + "/refining-contracts")
def refine(body: Refine, token: Token):
    return execute(token, body, workshop.REFINE)


def pending(token, refining):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        now = database_time(db)
        return {"serverTime": now, "contracts": workshop.contracts(db, player["id"], refining, now)}


@router.get(SHOP + "/contracts")
def contracts(token: Token):
    return pending(token, False)


@router.get(SHOP + "/refining-contracts")
def refining_contracts(token: Token):
    return pending(token, True)


@router.post(SHOP + "/contracts/{cid}/claim")
def claim(cid: UUID, body: Claim, token: Token):
    return execute(token, body, "claim", cid)


@router.post(SHOP + "/refining-contracts/{cid}/claim")
def claim_refined(cid: UUID, body: Version, token: Token):
    return execute(token, body, "claim_refined", cid)


# 고정 community 경로를 먼저 등록해 샘플 공방의 응답 형식을 유지한다.
CITY_SHOP = "/workshops/{facility}"


def visitor(db, token, request, facility):
    _, player, _ = lock_roster(db, token)
    city.visit(db, request.app.state.fields, player, facility)
    return player


@router.get(CITY_SHOP + "/refining-catalog")
def city_refining_catalog(facility: str, request: Request, token: Token):
    with connect() as db:
        visitor(db, token, request, facility)
        return city.refining_catalog(facility)


@router.get(CITY_SHOP + "/refining-quote")
def city_refining_quote(facility: str, request: Request, token: Token, collectionId: str, grade: Grade,
                        quantity: int = Query(1, ge=1, le=1000)):
    with connect() as db:
        player = visitor(db, token, request, facility)
        return city.refining_quote(player, facility, collectionId, grade, quantity)


@router.post(CITY_SHOP + "/refining-contracts")
def city_refine(facility: str, body: Refine, request: Request, token: Token):
    return execute(token, body, workshop.REFINE, facility=facility, fields=request.app.state.fields)


@router.get(CITY_SHOP + "/refining-contracts")
def city_refining_contracts(facility: str, request: Request, token: Token, after: UUID | None = None):
    with connect() as db:
        player = visitor(db, token, request, facility)
        return city.page(db, player, facility, "refining", after, database_time(db))


@router.post(CITY_SHOP + "/refining-contracts/{cid}/claim")
def city_refining_claim(facility: str, cid: UUID, body: Version, request: Request, token: Token):
    return execute(token, body, "claim_refined", cid, facility, request.app.state.fields)


@router.get("/refining-results/{rid}")
def refining_result(rid: UUID, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        row = db.execute('''SELECT * FROM game.refining_contracts WHERE owner_player_id=%s
            AND request_id=%s AND facility_id<>%s''', (player["id"], str(rid), workshop.FACILITY)).fetchone()
        require(row, "WORKSHOP_RESULT_NOT_FOUND", "정제 계약을 찾을 수 없습니다.", 404)
        require(row["claimed_at"] is not None or city.verified_refining(db, row), workshop.REVIEW, workshop.GUIDANCE)
        return dict(city.receipt(row), requestId=str(rid), claimedAt=row["claimed_at"])


CityKind = Literal["craft", "repair", "material", "consumable"]
Product = Literal["craft", "material", "consumable"]


class MaterialInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    materialId: str = Field(min_length=1, max_length=100)
    quantity: int = Field(strict=True, ge=1, le=10000)


class BatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batchId: str = Field(min_length=1, max_length=200)
    quantity: int = Field(strict=True, ge=1, le=10000)


class ProductionQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Product = "craft"
    targetId: str = Field(min_length=1, max_length=100)
    quantity: int = Field(default=1, strict=True, ge=1, le=1000)
    materialInputs: list[MaterialInput] = Field(min_length=1, max_length=50)
    batchInputs: list[BatchInput] | None = Field(default=None, min_length=1, max_length=50)


class CityOrder(Craft):
    kind: CityKind
    materialInputs: list[MaterialInput] | None = Field(default=None, min_length=1, max_length=50)
    batchInputs: list[BatchInput] | None = Field(default=None, min_length=1, max_length=50)


class CityClaim(Version):
    kind: CityKind


@router.get(CITY_SHOP + "/catalog")
def city_catalog(facility: str, request: Request, token: Token, kind: Product = "craft"):
    with connect() as db:
        player = visitor(db, token, request, facility)
        return dict(items=[production.options(player["data"], kind, key, spec)
                           for key, spec in production.recipes(kind).items()])


def estimate_city(request, token, facility, kind, target, quantity, materials=None, batches=None):
    with connect() as db:
        player = visitor(db, token, request, facility)
        q, digest = production.quote(db, player, facility, kind, target, quantity, materials, batches)
        entries = []
        for part in q.get("materialAllocation", []):
            key = part["materialId"]
            spec = catalog()[production.group(key)][key]
            entries.append(dict(part, nameTranslations=production.names(spec)))
        return dict(quote=workshop.public_quote(q), quoteToken=digest, materials=entries,
                    playerVersion=player["data"]["version"], ownedCoins=player["data"]["coins"])


@router.get(CITY_SHOP + "/quote")
def city_quote(facility: str, request: Request, token: Token, kind: CityKind, targetId: str,
               quantity: int = Query(1, ge=1, le=1000)):
    return estimate_city(request, token, facility, kind, targetId, quantity)


@router.post(CITY_SHOP + "/production-quote")
def city_production(facility: str, request: Request, token: Token, body: ProductionQuote):
    return estimate_city(request, token, facility, body.kind, body.targetId, body.quantity,
                         body.materialInputs, body.batchInputs)


@router.post(CITY_SHOP + "/contracts")
def city_order(facility: str, request: Request, token: Token, body: CityOrder):
    return execute(token, body, workshop.CITY_ORDER, facility=facility, fields=request.app.state.fields)


@router.get(CITY_SHOP + "/contracts")
def city_contracts(facility: str, request: Request, token: Token, kind: CityKind, after: UUID | None = None):
    with connect() as db:
        player = visitor(db, token, request, facility)
        return city.page(db, player, facility, kind, after, database_time(db))


@router.post(CITY_SHOP + "/contracts/{cid}/claim")
def city_claim(facility: str, request: Request, token: Token, cid: UUID, body: CityClaim):
    return execute(token, body, "city_claim", cid, facility, request.app.state.fields)


@router.get("/workshop-results/{rid}")
def city_result(rid: UUID, kind: CityKind, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        table = workshop.TABLES[kind]
        row = db.execute(f"""SELECT * FROM game.{table} WHERE owner_player_id=%s AND request_id=%s
            AND facility_id<>%s""", (player["id"], str(rid), workshop.FACILITY)).fetchone()
        require(row, "WORKSHOP_RESULT_NOT_FOUND", "공방 계약을 찾을 수 없습니다.", 404)
        q = row["quote"] if row["claimed_at"] is not None else workshop.verified_quote(db, row, kind)
        require(q, workshop.REVIEW, workshop.GUIDANCE)
        materials = q.get("requiredMaterials", q.get("selectedMaterials", q.get("definitionSnapshot", {}).get("recipe", [])))
        return dict(requestId=str(rid), kind=kind, contractId=row["id"], facilityId=row["facility_id"],
                    targetId=row.get("definition_id", row.get("instance_id")), expectedInstanceVersion=row.get("requested_version"),
                    costP=q["costP"], materials=materials, batches=q.get("requestedBatches", []), quantity=q.get("quantity", 1),
                    startedAt=row["started_at"], readyAt=row["ready_at"], claimedAt=row["claimed_at"])


class Sale(Command):
    materialId: str = Field(min_length=1, max_length=100)
    quantity: int = Field(strict=True, ge=1)
    policyVersion: int = Field(strict=True, ge=1)
    unitPriceP: int = Field(strict=True, ge=1)


class Citizenship(Command):
    policyVersion: int = Field(strict=True, ge=1)
    priceP: int = Field(strict=True, ge=1)
    quotedExpiresAt: float = Field(strict=True, ge=0, allow_inf_nan=False)


@router.get("/guilds/{facility}/materials")
def guild_materials(facility: str, request: Request, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        city.visit(db, request.app.state.fields, player, facility, "guild")
        return economy.materials(player["data"])


@router.get("/guilds/{facility}/material-quote")
def guild_quote(facility: str, request: Request, token: Token, materialId: str, quantity: int = Query(ge=1)):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        city.visit(db, request.app.state.fields, player, facility, "guild")
        return dict(playerVersion=player["data"]["version"], serverTime=database_time(db),
                    **economy.sale_quote(materialId, quantity))


@router.post("/guilds/{facility}/material-sales")
def guild_sell(facility: str, body: Sale, request: Request, token: Token):
    return execute(token, body, "material_sale", facility=facility, fields=request.app.state.fields)


@router.get("/guild-sales/{rid}")
def guild_result(rid: UUID, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        row = db.execute("SELECT receipt FROM game.guild_material_sales WHERE owner_player_id=%s AND request_id=%s",
                         (player["id"], str(rid))).fetchone()
        require(row, "GUILD_SALE_NOT_FOUND", "판매 결과를 찾을 수 없습니다.", 404)
        return row["receipt"]


@router.get("/guilds/{facility}/citizenship-quote")
def citizenship_quote(facility: str, request: Request, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        name = city.visit(db, request.app.state.fields, player, facility, "guild")
        return economy.quote(db, name, database_time(db))


@router.post("/guilds/{facility}/citizenship-purchases")
def citizenship(facility: str, body: Citizenship, request: Request, token: Token):
    return execute(token, body, "citizenship", facility=facility, fields=request.app.state.fields)


class BuyCard(Command):
    cardId: str = Field(pattern=r"^[a-z][a-z0-9-]*$", max_length=100)
    definitionVersion: int = Field(strict=True, ge=1)
    priceP: int = Field(strict=True, ge=1)


@account_router.get("/v1/accounts/me/skill-cards")
def owned_cards(token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        return economy.card_list(player["data"])


@router.get("/bookshops/{facility}/skill-cards")
def bookshop(facility: str, request: Request, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        city.visit(db, request.app.state.fields, player, facility, "bookshop")
        return dict(economy.card_list(player["data"]), catalog=economy.bookshop(db, player, facility, database_time(db)))


@router.post("/bookshops/{facility}/skill-card-purchases")
def buy_card(facility: str, request: Request, body: BuyCard, token: Token):
    return execute(token, body, "buy_card", facility=facility, fields=request.app.state.fields, card=body.cardId)


@account_router.post("/v1/accounts/me/skill-cards/{card}/use")
def use_card(card: str, body: Command, token: Token):
    return execute(token, body, "use_card", card=card)
