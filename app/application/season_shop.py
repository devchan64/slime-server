"""세션과 명단을 잠근 상태에서 계정 잔액과 시즌 구매 한도를 다시 계산한다."""
from psycopg.types.json import Jsonb

from app import costume_policy, rule_codes
from app.application.world_access import require_current_world, require_season_action
from app.channel_jobs import database_time
from app.domain import world_channels, game_states
from app.domain.player import VERSION, advance_version
from app.domain.rewards import COINS
from app.player_rest import MODE
from app.repositories.players import save_progress
from app.rule_errors import require

PATH = "/v1/world/season-shop"
COSTUME = "costume"
COSTUMES = "costumes"
LISTINGS = "seasonShopCostumes"
DEFAULT = "defaultCostumeId"
DESIGN = "default"
SHOP = "seasonShop"
BALANCE = "balance"
OFFERS = "offers"
CATEGORY = "category"
PRICE = "price"
LIMIT = "limit"
USED = "used"
QUANTITY = "quantity"
KEY = "costumeId"
AVAILABLE = "available"
RECEIPT = "receipt"
COMMAND = "command"
COIN_PRICE, COIN_AMOUNT, COIN_LIMIT = 20, 10, 2
COSTUME_PRICE, COSTUME_LIMIT = 50, 1


def wearable(spec):
    """연령 증명이 필요한 상품은 검증 수단이 연결될 때까지 판매를 보류한다."""
    return (spec.get("ageVerificationRequired") is False and "minimumRequiredAge" in spec
            and spec["minimumRequiredAge"] is None and spec.get("designId") == DESIGN
            and spec.get("designVersion") == 1 and isinstance(spec.get(VERSION), int)
            and spec[VERSION] > 0 and all(spec.get("nameTranslations", {}).get(lang) for lang in ("ko", "en")))


def catalogue(db, owner, player):
    require_current_world(player)
    require_season_action(player, database_time(db))
    data = player["data"]
    require(data[MODE] in (game_states.PLAYER_LOBBY, game_states.PLAYER_FIELD),
            rule_codes.INVALID_STATE, "전투를 마친 뒤 구매하세요.")
    world, season = data[world_channels.WORLD], data[world_channels.SEASON]
    totals = db.execute("""
        SELECT (SELECT coalesce(sum(points),0) FROM game.world_season_awards WHERE owner_id=%s)
                - coalesce(sum(price),0) AS balance,
               count(*) FILTER (WHERE category=%s) AS coins,
               count(*) FILTER (WHERE category=%s) AS costume
        FROM (SELECT price, CASE WHEN world_id=%s AND season_id=%s THEN category END AS category
              FROM game.world_shop_orders WHERE owner_id=%s) orders""",
        (owner, COINS, COSTUME, world, season, owner)).fetchone()
    offers = [dict(category=COINS, price=COIN_PRICE, quantity=COIN_AMOUNT, limit=COIN_LIMIT,
                   used=totals[COINS], costumeId=None, available=True, version=1)]
    series, rules = costume_policy.policy()
    owned = {row["costume_id"] for row in db.execute(
        "SELECT costume_id FROM game.account_costumes WHERE owner_id=%s", (owner,)).fetchall()}
    listings = series.get(LISTINGS, {}).get(season, [])
    for key in dict.fromkeys(listings):
        spec = rules[COSTUMES].get(key)
        if key == rules[DEFAULT] or not spec or not wearable(spec):
            continue
        offers.append(dict(category=COSTUME, price=COSTUME_PRICE, quantity=1, limit=COSTUME_LIMIT,
                           used=totals[COSTUME], costumeId=key, available=key not in owned,
                           version=spec[VERSION], nameTranslations=spec["nameTranslations"]))
    return dict(worldId=world, seasonId=season, characterId=player["id"], expectedVersion=data[VERSION],
                balance=totals[BALANCE], offers=offers)


def purchase(db, owner, player, body):
    """응답 유실 시 동일 주문만 재전송한다. 영수증과 지급은 호출자의 트랜잭션에서 함께 저장한다."""
    command = body.model_dump(mode="json")
    prior = db.execute("""SELECT command,receipt FROM game.world_shop_orders
                          WHERE owner_id=%s AND request_id=%s""", (owner, body.requestId)).fetchone()
    if prior:
        require(prior[COMMAND] == command and player["id"] == body.characterId,
                rule_codes.IDEMPOTENCY_CONFLICT, "기존 주문과 요청이 다릅니다.")
        return prior[RECEIPT]
    shop = catalogue(db, owner, player)
    offer = next((item for item in shop[OFFERS] if item[KEY] == body.costumeId), None)
    require(offer and offer[AVAILABLE] and offer[VERSION] == body.productVersion
            and offer[PRICE] == body.price and shop[BALANCE] == body.balance
            and all(shop[k] == command[k] for k in ("worldId", "seasonId", "characterId", "expectedVersion")),
            rule_codes.STATE_CHANGED, "상품과 잔액을 다시 확인하세요.")
    require(offer[USED] < offer[LIMIT] and body.balance >= body.price,
            rule_codes.INVALID_STATE, "시즌 구매 한도와 잔액을 확인하세요.")
    now = database_time(db)
    require_season_action(player, now)
    data = player["data"]
    if offer[CATEGORY] == COINS:
        data[COINS] += offer[QUANTITY]
    else:
        spec = costume_policy.policy()[1][COSTUMES][body.costumeId]
        acquisition = dict(source=SHOP, requestId=str(body.requestId), acquiredAt=now, definitionSnapshot=spec)
        inserted = db.execute("""INSERT INTO game.account_costumes(owner_id,costume_id,acquisition)
            VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING costume_id""",
            (owner, body.costumeId, Jsonb(acquisition))).fetchone()
        require(inserted, rule_codes.INVALID_STATE, "이미 보유한 의상입니다.")
    advance_version(data)
    save_progress(db, player["id"], data)
    receipt = dict(**offer, requestId=str(body.requestId), characterId=body.characterId, worldId=body.worldId,
                   seasonId=body.seasonId, balance=body.balance-body.price, purchasedAt=now)
    db.execute("""INSERT INTO game.world_shop_orders
        (owner_id,request_id,world_id,season_id,player_id,category,purchase_number,price,command,receipt)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (owner, body.requestId, body.worldId, body.seasonId, body.characterId, offer[CATEGORY],
         offer[USED]+1, body.price, Jsonb(command), Jsonb(receipt)))
    return receipt
