"""플레이어 버전, 명령 영수증, 인벤토리와 계약 변경을 함께 커밋한다."""

from app.domain.action_practice import MAX_STEPS
from app.domain.skill_loadout import ActionSource
from app.domain import world_gear
from app.domain import item_codes
from app.domain.equipment_slots import LOADOUT_SLOTS
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app import order_commands as orders, workshop_water
from app import postgres_game_city as city
from app import postgres_game_economy as economy
from app import postgres_game_production as production
from app import postgres_game_workshop as workshop
from app.application import inventory_queries
from app.application.item_operations import (
    execute as execute,
)
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.db import connect
from app.order_commands import BatchInput as BatchInput
from app.order_commands import CityKind as CityKind
from app.order_commands import CityOrder as CityOrder
from app.order_commands import Command as Command
from app.order_commands import Craft as Craft
from app.order_commands import Grade as Grade
from app.order_commands import Kind as Kind
from app.order_commands import MaterialInput as MaterialInput
from app.order_commands import Order as Order
from app.order_commands import Refine as Refine
from app.order_commands import Version as Version
from app.order_commands import command_digest as command_digest
from app.postgres_game_inventory import catalog
from app.postgres_game_players import access_token

router = APIRouter(prefix="/v1/game")
account_router = APIRouter()
SHOP = "/workshops/" + workshop.FACILITY
Token = Annotated[str, Depends(access_token)]


PRACTICE_PATH = "/actions/practice"


class Practice(Command):
    actionId: str = Field(min_length=1)
    sourceKind: ActionSource
    facilityId: str | None = Field(default=None, min_length=1)
    eventId: str | None = Field(default=None, min_length=1)
    moves: list[Annotated[str, Field(min_length=36, max_length=36)]] = Field(max_length=MAX_STEPS)


@router.post(PRACTICE_PATH)
def practice_action(body: Practice, request: Request, token: Token):
    return execute(token, body, orders.PRACTICE, facility=body.facilityId, fields=request.app.state.fields)


STUDY_PATH = "/knowledge/study"


class Study(Command):
    knowledgeId: str = Field(min_length=1)
    targetLevel: int = Field(strict=True, ge=0)
    facilityId: str | None = Field(default=None, min_length=1)


@router.post(STUDY_PATH)
def study(body: Study, request: Request, token: Token):
    return execute(token, body, orders.STUDY, facility=body.facilityId, fields=request.app.state.fields)


class ReviewAction(Command):
    battleId: UUID
    actionId: str = Field(min_length=1, max_length=80)


REVIEW_PATH = "/battle-reviews"


@router.post(REVIEW_PATH)
def review_battle(body: ReviewAction, token: Token):
    return execute(token, body, orders.REVIEW_ACTION)


class Loadout(Command):
    slot: Literal[*LOADOUT_SLOTS]
    instanceId: UUID | None
    expectedInstanceVersion: int | None = Field(strict=True, ge=1)

    @model_validator(mode="after")
    def paired(self):
        if (self.instanceId is None) != (self.expectedInstanceVersion is None):
            raise ValueError("장비 ID와 버전을 함께 지정하세요.")
        return self


class Use(Command):
    itemId: str = Field(min_length=1, max_length=80)


class Claim(Version):
    kind: Kind


@router.get("/equipment")
def equipment(token: Token, after: UUID | None = None, includeRefining: bool = False):
    with connect() as db:
        return inventory_queries.equipment(db, token, after, includeRefining)


@router.get("/equipment/{instance_id}/history")
def equipment_history(instance_id: UUID, token: Token, before: int | None = Query(None, ge=1, le=2**53-1)):
    with connect() as db:
        return inventory_queries.equipment_history(db, instance_id, token, before)


@router.post("/equipment/loadout")
def loadout(body: Loadout, token: Token):
    return execute(token, body, orders.LOADOUT)


@router.post(orders.RAW_PROTECTION_PATH)
def protect_material(body: orders.RawProtection, token: Token):
    return execute(token, body, orders.RAW_PROTECTION)


@router.post("/consumables/use")
def use(body: Use, token: Token, request: Request):
    return execute(token, body, orders.CONSUME, fields=request.app.state.fields)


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
                if key not in world_gear.PRODUCTS
                if kind == item_codes.CRAFT or key in items["consumablePolicy"]["itemIds"]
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
    return execute(token, body, orders.CLAIM, cid)


@router.post(SHOP + "/refining-contracts/{cid}/claim")
def claim_refined(cid: UUID, body: Version, token: Token):
    return execute(token, body, orders.CLAIM_REFINED, cid)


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
def city_refining_quote(
    facility: str,
    request: Request,
    token: Token,
    collectionId: str,
    grade: Grade,
    quantity: int = Query(1, ge=1, le=1000),
):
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
    return execute(token, body, orders.CLAIM_REFINED, cid, facility, request.app.state.fields)


@router.get("/refining-results/{rid}")
def refining_result(rid: UUID, token: Token):
    with connect() as db:
        return inventory_queries.refining_result(db, rid, token)


Product = Literal["craft", "material", "consumable"]


class ProductionQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Product = "craft"
    targetId: str = Field(min_length=1, max_length=100)
    quantity: int = Field(default=1, strict=True, ge=1, le=1000)
    materialInputs: list[MaterialInput] = Field(min_length=1, max_length=50)
    batchInputs: list[BatchInput] | None = Field(default=None, min_length=1, max_length=50)


class CityClaim(Version):
    kind: CityKind


class WaterPurchase(Command):
    quantity: int = Field(strict=True, ge=1, le=1000)
    unitPriceP: int = Field(strict=True, ge=1)
    policyVersion: int = Field(strict=True, ge=1)


@router.post(CITY_SHOP + workshop_water.WATER_PURCHASE_PATH)
def buy_workshop_water(facility: str, body: WaterPurchase, request: Request, token: Token):
    return execute(token, body, orders.BUY_WORKSHOP_WATER, facility=facility, fields=request.app.state.fields)


@router.get(CITY_SHOP + "/catalog")
def city_catalog(facility: str, request: Request, token: Token, kind: Product = "craft"):
    with connect() as db:
        player = visitor(db, token, request, facility)
        offer = workshop_water.water_offer(player, facility) if kind == item_codes.CONSUMABLE else None
        return dict(
            **(dict(waterOffer=offer) if offer else {}),
            items=[
                production.options(player["data"], kind, key, spec)
                for key, spec in production.recipes(kind).items()
                if key not in world_gear.PRODUCTS or world_gear.is_world_player(player["data"])
            ]
        )


def estimate_city(request, token, facility, kind, target, quantity, materials=None, batches=None):
    with connect() as db:
        player = visitor(db, token, request, facility)
        q, digest = production.quote(db, player, facility, kind, target, quantity, materials, batches)
        entries = []
        for part in q.get("materialAllocation", []):
            key = part["materialId"]
            spec = catalog()[production.group(key)][key]
            entries.append(dict(part, nameTranslations=production.names(spec)))
        return dict(
            quote=workshop.public_quote(q),
            quoteToken=digest,
            materials=entries,
            playerVersion=player["data"]["version"],
            ownedCoins=player["data"]["coins"],
        )


@router.get(CITY_SHOP + "/quote")
def city_quote(
    facility: str,
    request: Request,
    token: Token,
    kind: CityKind,
    targetId: str,
    quantity: int = Query(1, ge=1, le=1000),
):
    return estimate_city(request, token, facility, kind, targetId, quantity)


@router.post(CITY_SHOP + "/production-quote")
def city_production(facility: str, request: Request, token: Token, body: ProductionQuote):
    return estimate_city(
        request,
        token,
        facility,
        body.kind,
        body.targetId,
        body.quantity,
        body.materialInputs,
        body.batchInputs,
    )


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
    return execute(token, body, orders.CITY_CLAIM, cid, facility, request.app.state.fields)


@router.get("/workshop-results/{rid}")
def city_result(rid: UUID, kind: CityKind, token: Token):
    with connect() as db:
        return inventory_queries.city_result(db, rid, kind, token)


class SaleBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batchId: str = Field(min_length=1, max_length=100)
    version: int = Field(strict=True, ge=1)
    source: str = Field(min_length=1, max_length=50)


class Sale(Command):
    # 기존 자동 선택 거래의 요청 해시를 보존한다.
    rawBatch: SaleBatch | None = Field(default=None, exclude_if=lambda value: value is None)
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
        return dict(
            playerVersion=player["data"]["version"],
            serverTime=database_time(db),
            **economy.sale_quote(materialId, quantity),
        )


@router.post("/guilds/{facility}/material-sales")
def guild_sell(facility: str, body: Sale, request: Request, token: Token):
    return execute(token, body, orders.MATERIAL_SALE, facility=facility, fields=request.app.state.fields)


@router.get("/guild-sales/{rid}")
def guild_result(rid: UUID, token: Token):
    with connect() as db:
        return inventory_queries.guild_result(db, rid, token)


@router.get("/guilds/{facility}/citizenship-quote")
def citizenship_quote(facility: str, request: Request, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        name = city.visit(db, request.app.state.fields, player, facility, "guild")
        return economy.quote(db, name, database_time(db))


@router.post("/guilds/{facility}/citizenship-purchases")
def citizenship(facility: str, body: Citizenship, request: Request, token: Token):
    return execute(token, body, orders.CITIZENSHIP, facility=facility, fields=request.app.state.fields)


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
        return dict(
            economy.card_list(player["data"]),
            catalog=economy.bookshop(db, player, facility, database_time(db)),
        )


@router.post("/bookshops/{facility}/first-lesson")
def first_lesson(facility: str, request: Request, body: Command, token: Token):
    return execute(token, body, orders.FIRST_LESSON, facility=facility, fields=request.app.state.fields)


@router.post("/bookshops/{facility}/skill-card-purchases")
def buy_card(facility: str, request: Request, body: BuyCard, token: Token):
    return execute(
        token, body, orders.BUY_CARD, facility=facility, fields=request.app.state.fields, card=body.cardId
    )


@account_router.post("/v1/accounts/me/skill-cards/{card}/use")
def use_card(card: str, body: Command, token: Token):
    return execute(token, body, orders.USE_CARD, card=card)
