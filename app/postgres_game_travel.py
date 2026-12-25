"""선택된 플레이어의 맵 전환, 경비센터 발급, 가람편 입력."""

from hashlib import sha256 as digest256
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app.postgres_game_documents import PERMIT_ITEM
from app.postgres_game_economy import barter, group
from app.postgres_game_inventory import debit

from app import postgres_game_story as story
from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game_encounter import Command
from app.postgres_game_maps import INITIAL_MAPS
from app.postgres_game_players import access_token, lock_roster, snapshot
from app.rule_errors import require
from app.story_release import read_image, portraits, story_root
from app.waypoints import waypoint_arrival

router = APIRouter()
Token = Annotated[str, Depends(access_token)]


class Transition(Command):
    connectionId: str = Field(min_length=1, max_length=80)


class Payment(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    cashP: int = Field(ge=0)
    materials: dict[str, Annotated[int, Field(gt=0)]] = Field(min_length=1)


class Purchase(Command):
    policyVersion: int = Field(strict=True, ge=1)
    priceP: int = Field(strict=True, ge=1)
    quotedExpiresAt: float = Field(strict=True, ge=0, allow_inf_nan=False)
    payment: Payment | None = None


class Story(Command):
    action: str = Field(min_length=1, max_length=100)
    stepRequestId: str | None = Field(default=None, max_length=160)


def source(db, player, maps):
    data = player["data"]
    require(
        not player["active"]
        and data.get("mode") == "FIELD"
        and not data.get("battleId")
        and not data.get("healthRecoveryPending")
        and not data.get("fieldRestStartedAt"),
        "INVALID_STATE",
        "이동 가능한 필드 캐릭터가 필요합니다.",
    )
    row = db.execute(
        """SELECT map_definition_id FROM game.channel_directory WHERE channel_id=%s""", (player["channel"],)
    ).fetchone()
    field = row and maps.get(row["map_definition_id"])
    require(field and field.get("view"), "WORLD_UNAVAILABLE", "맵 설정을 확인하세요.")
    return field


def guard_quote(field, data, guard, now):
    center = next((g for g in field["view"]["guardCenters"] if g["id"] == guard), None)
    require(
        center and center["position"] == data["position"], "GUARD_REQUIRED", "경비센터 위치를 확인하세요."
    )
    policy = field["policy"]
    return {
        "guardCenterId": guard,
        "cityId": center["cityId"],
        "policyVersion": policy["version"],
        "priceP": policy["issuancePriceP"],
        "validitySeconds": policy["validitySeconds"],
        "serverTime": now,
        "expiresAt": now + policy["quoteSeconds"],
    }


def admitted(player, city, now, maps):
    data = player["data"]
    for r in data.get("citizenships", []):
        if r["cityId"] == city and r["playerId"] == player["id"] and r["startsAt"] <= now < r["expiresAt"]:
            return True
    issuers = {g["id"] for f in maps.values() for g in f["view"]["guardCenters"] if g["cityId"] == city}
    for r in data.get("travelerPermits", []):
        if (
            r["cityId"] == city
            and r["playerId"] == player["id"]
            and r["issuerId"] in issuers
            and r["itemId"] == PERMIT_ITEM
            and r["issuedAt"] <= now < r["expiresAt"]
            and r["expiresAt"] == r["issuedAt"] + maps[city]["policy"]["validitySeconds"]
        ):
            return True
    return False


def issue(player, field, maps, guard, body, now):
    data = player["data"]
    q = guard_quote(field, data, guard, now)
    require(
        now < body.quotedExpiresAt <= q["expiresAt"]
        and q["priceP"] == body.priceP
        and q["policyVersion"] == body.policyVersion,
        "STATE_CHANGED",
        "발급 견적을 다시 조회하세요.",
    )
    require(
        not admitted(player, q["cityId"], now, maps), "ALREADY_ADMITTED", "이미 유효한 입장 권한이 있습니다."
    )
    if body.payment:
        barter(data, body.payment, q["priceP"])
        for key, count in body.payment.materials.items():
            debit(data, group(key), key, count)
        data["coins"] -= body.payment.cashP
    else:
        require(data.get("coins", 0) >= q["priceP"], "INSUFFICIENT_COINS", "발급 비용이 부족합니다.")
        data["coins"] -= q["priceP"]
    permit = {
        "instanceId": str(uuid4()),
        "itemId": PERMIT_ITEM,
        "playerId": player["id"],
        "cityId": q["cityId"],
        "issuerId": guard,
        "issuedAt": now,
        "expiresAt": now + q["validitySeconds"],
    }
    data.setdefault("travelerPermits", []).append(permit)
    rid = str(body.requestId)
    records = data.setdefault("travelerPermitPurchases", {})
    require(rid not in records, "IDEMPOTENCY_CONFLICT", "이미 사용된 발급 요청입니다.")
    purchase = dict(guardCenterId=guard, policyVersion=body.policyVersion, priceP=body.priceP,
                    quotedExpiresAt=body.quotedExpiresAt)
    if body.payment:
        purchase["payment"] = body.payment.model_dump()
    receipt = dict(requestId=rid, permit=permit, **purchase)
    records[rid] = dict(request=purchase, receipt=receipt)
    return {"permit": permit, "receipt": receipt}


def execute(token, maps, body, kind, guard=None):
    rid = str(body.requestId)
    digest = digest256(f"{kind}:{guard}:{body.model_dump_json()}".encode()).hexdigest()
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        pid, data = player["id"], player["data"]
        previous = db.execute(
            "SELECT hash,result FROM game.commands WHERE player=%s AND request_id=%s", (pid, rid)
        ).fetchone()
        if previous:
            require(previous["hash"] == digest, "IDEMPOTENCY_CONFLICT", "다른 명령에 사용한 요청 ID입니다.")
            return previous["result"]
        require(data.get("version") == body.expectedVersion, "STALE_STATE", "플레이어 버전을 확인하세요.")
        field = source(db, player, maps)
        channels = {player["channel"]: field["name"]}
        if kind == "transition":
            require(not data.get("partyId"), "PARTY_LEAVE_REQUIRED", "파티를 먼저 탈퇴하세요.")
            gate = next((g for g in field["connections"] if g["id"] == body.connectionId), None)
            require(
                gate and data["position"] == {"column": gate["column"], "row": gate["row"]},
                "INVALID_CONNECTION",
                "해당 웨이포인트 위에서 이동하세요.",
            )
            dest = gate["target"]
            require(
                data.get("achievementSeasonId") == "initial" and dest in INITIAL_MAPS,
                "STORY_MAP_LOCKED",
                "해당 시즌에서 이용할 수 없는 맵입니다.",
                403,
            )
            channels[dest] = dest
        rows = db.execute(
            """SELECT c.id,c.data,d.map_definition_id FROM game.channels c
            JOIN game.channel_directory d ON d.channel_id=c.id WHERE c.id=ANY(%s) ORDER BY c.id FOR UPDATE OF c""",
            (list(channels),),
        ).fetchall()
        require(
            len(rows) == len(channels)
            and all(
                r["data"].get("status") == "OPEN"
                and r["data"].get("mapDefinitionId") == r["map_definition_id"] == channels[r["id"]]
                for r in rows
            ),
            "CHANNEL_CLOSED",
            "출발 또는 도착 채널을 확인하세요.",
        )
        now = database_time(db)
        from app.postgres_game_recovery import settle, sync_town
        settle(player, maps, now)
        if kind == "transition":
            from app.postgres_game_population import check_seat
            check_seat(db, dest, now)
            target = maps[dest]
            if target.get("town"):
                require(
                    admitted(player, dest, now, maps),
                    "CITY_ENTRY_PERMIT_REQUIRED",
                    "시민권 또는 여행자증명서가 필요합니다.",
                    403,
                )
            arrival = waypoint_arrival(field["view"], gate, target["view"])
            data.pop("spectatorResult", None)
            data.pop("spectatedBattleId", None)
            data.update(position=arrival, lastPosition=arrival, lastMapId=dest, movedAt=now)
            data.pop("scoutingRepeatHistory", None)
            player.update(channel=dest, epoch=player["epoch"] + 1, head=0)
            result = {"mapId": dest, "position": arrival}
        elif kind == "permit":
            result = issue(player, field, maps, guard, body, now)
        else:
            result = story.act(db, player, field, body, now, maps)
        sync_town(data, maps, now)
        player["head"] += 1
        data["version"] += 1
        db.execute(
            "UPDATE game.players SET data=%s,channel=%s,epoch=%s,head=%s WHERE id=%s",
            (Jsonb(data), player["channel"], player["epoch"], player["head"], pid),
        )
        result["state"] = snapshot(db, session, player)
        result.update(
            ok=True,
            kind=kind,
            requestId=rid,
            version=data["version"],
            epoch=player["epoch"],
            cursor=player["head"],
        )
        db.execute(
            "INSERT INTO game.commands(player,request_id,hash,result,created) VALUES (%s,%s,%s,%s,%s)",
            (pid, rid, digest, Jsonb(result), now),
        )
        db.execute(
            "INSERT INTO game.events(player,epoch,seq,payload,created) VALUES (%s,%s,%s,%s,%s)",
            (
                pid,
                player["epoch"],
                player["head"],
                Jsonb(dict(result["state"], stream="field-1")),
                now,
            ),
        )
        return result


@router.post("/v1/maps/transitions")
def transition(body: Transition, request: Request, token: Token):
    return execute(token, request.app.state.fields, body, "transition")


@router.get("/v1/maps/current")
def current_map(request: Request, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        return source(db, player, request.app.state.fields)["view"]


@router.get("/v1/game/guard-centers/{guard}/traveler-permit-quote")
def quote(guard: str, request: Request, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        field = source(db, player, request.app.state.fields)
        return guard_quote(field, player["data"], guard, database_time(db))


@router.post("/v1/game/guard-centers/{guard}/traveler-permit-purchases")
@router.post("/v2/game/guard-centers/{guard}/traveler-permit-purchases")
def purchase(guard: str, body: Purchase, request: Request, token: Token):
    return execute(token, request.app.state.fields, body, "permit", guard)


@router.get("/v1/game/story/opening")
def opening():
    return story.opening()


@router.post("/v1/game/story/prologue")
def prologue(body: Story, request: Request, token: Token):
    return execute(token, request.app.state.fields, body, "story")


@router.get("/v1/game/story/illustrations/{asset}")
def illustration(asset: str, sha256: str | None = None):
    doc = story.release()[0]
    root = story_root()
    if asset not in doc["assets"]:
        doc = {"assets": portraits(root)}
    record = doc["assets"].get(asset)
    if not record or (sha256 is not None and record["sha256"] != sha256):
        raise HTTPException(404, "등록된 삽화가 없습니다.")
    try:
        data = read_image(doc, asset, root)
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "삽화 원본을 확인하세요.") from exc
    cache = "public, max-age=31536000, immutable" if sha256 else "no-cache"
    return Response(data, media_type="image/webp", headers={"Cache-Control": cache})


@router.post("/v1/game/guard-centers/{guard}/traveler-permit-barter-quote")
def barter_quote(guard: str, body: Payment, request: Request, token: Token):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        field = source(db, player, request.app.state.fields)
        q = guard_quote(field, player["data"], guard, database_time(db))
        return dict(q, payment=barter(player["data"], body, q["priceP"]))
