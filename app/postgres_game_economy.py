"""도시별 시민권 가격과 길드 매입. 가격 기준은 한국 시각 매일 04시다."""
from app.domain import raw_stock, story_regions
from app.domain import item_codes
from app.domain import facility_codes
from app.domain.rewards import COINS, apply_currency_reward, pay_cost
from app import rule_codes, trace_story
import calendar
from datetime import datetime, timedelta
from functools import lru_cache
from uuid import uuid4
from zoneinfo import ZoneInfo

import yaml
from psycopg.types.json import Jsonb
from slime_engine.costs import BASIS_POINTS, relative_rates, scale_amount_nearest

from app.channel_jobs import database_time
from app.content_release import collect
from app.item_catalog import cards, learned_card_subject
from app.domain.action_practice import CARD_RECEIPTS, GUIDE
from app.domain.action_learning import OPPORTUNITIES
from app.learning_policy import grant_skill
from app.domain.player import VERSION
from app.postgres_game_city import facilities
from app.postgres_game_inventory import catalog, debit
from app.postgres_game_production import policies, group, names
from app.rule_errors import require

MIN_CITY_RATE = BASIS_POINTS
BASE_CITY_RATE = 2 * BASIS_POINTS
MAX_CITY_RATE = 3 * BASIS_POINTS
ISSUANCE_PRICE = "issuanceBasePriceP"
CARD_PRICE = "basePriceP"
POLICY_VERSION = "version"
QUOTE_SECONDS = "quoteSeconds"
SEOUL = ZoneInfo("Asia/Seoul")
SNAPSHOT_LOCK = 73916
SNAPSHOT_VERSION = 4


def window(now):
    current = datetime.fromtimestamp(now, SEOUL)
    start = current.replace(hour=4, minute=0, second=0, microsecond=0)
    if current < start:
        start -= timedelta(days=1)
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


def expiry(now):
    issue = datetime.fromtimestamp(now, SEOUL)
    day = min(issue.day, calendar.monthrange(issue.year + 1, issue.month)[1])
    return issue.replace(year=issue.year + 1, day=day).timestamp()


def rates(counts: dict[str, int]) -> dict[str, int]:
    """도시 평균 대비 비율을 정수로 반올림한다. 집계가 비면 모든 도시에 기준 배율을 쓴다."""
    return relative_rates(counts, base=BASE_CITY_RATE, minimum=MIN_CITY_RATE, maximum=MAX_CITY_RATE)


@lru_cache(maxsize=1)
def registered_cities():
    """도시 등록이 기준이다. 길드 개점 전의 도시도 평균에 포함한다."""
    index = yaml.safe_load(collect()[facility_codes.CITY_INDEX])
    return frozenset(index["data"]["includes"][facility_codes.CITIES])


def paid_counts(db, start, cities):
    counts = dict.fromkeys(cities, 0)
    rows = db.execute("""SELECT r->>'cityId' AS city, count(DISTINCT p.id) AS n
        FROM game.players p CROSS JOIN LATERAL jsonb_array_elements(p.data->'citizenships') r
        WHERE r->>'source'='purchase' AND r->>'playerId'=p.id
        AND (r->>'startsAt')::double precision<=%s AND (r->>'expiresAt')::double precision>%s
        GROUP BY r->>'cityId'""", (start, start))
    for row in rows:
        if row["city"] in counts:
            counts[row["city"]] = row["n"]
    return counts


def valid_counts(counts):
    return all(type(value) is int and value >= 0 for value in counts.values())


def valid_snapshot(row, end):
    return (row and row["expires_at"] == end and row["policy_version"] == SNAPSHOT_VERSION
            and valid_counts(row["city_counts"]) and valid_counts(row["city_rates"])
            and row["city_rates"] == rates(row["city_counts"]))


def valid_addition(addition, original, end):
    if not addition or addition["observed_at"] >= end:
        return False
    counts = addition["city_counts"]
    city = addition["city_id"]
    return (city not in original and valid_counts(counts) and original.items() <= counts.items()
            and addition["rate"] == rates(counts).get(city))


def refresh_prices(db):
    """호출 트랜잭션에서 당일 집계를 직렬화한다. 기존 가격과 손상된 원본은 덮어쓰지 않는다."""
    db.execute("SELECT pg_advisory_xact_lock(%s)", (SNAPSHOT_LOCK,))
    now = database_time(db)
    start, end = window(now)
    row = db.execute("SELECT * FROM game.city_tax_snapshots WHERE starts_at=%s", (start,)).fetchone()
    cities = registered_cities()
    if row is None:
        counts = paid_counts(db, start, cities)
        db.execute("""INSERT INTO game.city_tax_snapshots
            (starts_at,expires_at,observed_at,policy_version,city_counts,city_rates)
            VALUES (%s,%s,%s,%s,%s,%s)""",
            (start, end, now, SNAPSHOT_VERSION, Jsonb(counts), Jsonb(rates(counts))))
        return
    if not valid_snapshot(row, end):
        return
    missing = cities.difference(row["city_counts"])
    if not missing:
        return
    additions = db.execute("""SELECT * FROM game.city_price_additions
        WHERE snapshot_start=%s""", (start,)).fetchall()
    counts = row["city_counts"].copy()
    for addition in additions:
        if not valid_addition(addition, row["city_counts"], end):
            return
        city = addition["city_id"]
        counts[city] = addition["city_counts"][city]
    missing = missing.difference(counts)
    if not missing or not valid_counts(counts):
        return
    counts.update(paid_counts(db, start, missing))
    prices = rates(counts)
    for city in sorted(missing):
        db.execute("""INSERT INTO game.city_price_additions
            (snapshot_start,city_id,observed_at,city_counts,rate) VALUES (%s,%s,%s,%s,%s)""",
            (start, city, now, Jsonb(counts), prices[city]))


@lru_cache(maxsize=1)
def citizenship_policy():
    return yaml.safe_load(collect()["ledger/economy/citizenship-prices.yaml"])["data"]


def city_rate(db, city, now):
    start, end = window(now)
    row = db.execute("SELECT * FROM game.city_tax_snapshots WHERE starts_at=%s", (start,)).fetchone()
    require(valid_snapshot(row, end) and city in registered_cities(),
            rule_codes.TRANSACTION_UNAVAILABLE, "도시 가격 집계를 확인하세요.", 503)
    if city in row["city_rates"]:
        return row["city_rates"][city]
    addition = db.execute("""SELECT * FROM game.city_price_additions
        WHERE snapshot_start=%s AND city_id=%s AND observed_at<=%s""", (start, city, now)).fetchone()
    require(valid_addition(addition, row["city_counts"], end),
            rule_codes.TRANSACTION_UNAVAILABLE, "도시 가격 집계를 확인하세요.", 503)
    return addition["rate"]


def quote(db, city, now):
    _, end = window(now)
    policy = citizenship_policy()
    price = scale_amount_nearest(policy[ISSUANCE_PRICE], city_rate(db, city, now))
    return dict(policyVersion=policy[POLICY_VERSION], cityId=city, priceP=price, serverTime=now,
                expiresAt=min(now + policy[QUOTE_SECONDS], end))


def purchase(db, player, facility, body):
    db.execute("SELECT pg_advisory_xact_lock(%s)", (SNAPSHOT_LOCK,))
    now = database_time(db)
    city = facilities()[facility]["cityId"]
    q = quote(db, city, now)
    require(now < body.quotedExpiresAt <= q["expiresAt"], rule_codes.CITIZENSHIP_QUOTE_EXPIRED, "견적을 갱신하세요.")
    require((body.policyVersion, body.priceP) == (q["policyVersion"], q["priceP"]),
            rule_codes.STATE_CHANGED, "시민권 가격을 확인하세요.")
    data = player["data"]
    records = data.setdefault("citizenships", [])
    require(not any(r["cityId"] == city and r["startsAt"] <= now < r["expiresAt"] for r in records),
            rule_codes.CITIZENSHIP_ALREADY_VALID, "이미 유효한 시민권이 있습니다.")
    require(data["coins"] >= body.priceP, rule_codes.CITIZENSHIP_MONEY_REQUIRED, "발급 비용이 부족합니다.")
    rid = str(body.requestId)
    previous = data.setdefault("citizenshipPurchases", {})
    require(rid not in previous, rule_codes.IDEMPOTENCY_CONFLICT, "이미 사용한 발급 요청입니다.")
    record = dict(playerId=player["id"], cityId=city, source="purchase", startsAt=now, expiresAt=expiry(now))
    receipt = dict(requestId=rid, facilityId=facility, cityId=city, policyVersion=body.policyVersion,
                   priceP=body.priceP, issuedAt=now, citizenship=record)
    previous[rid] = dict(facilityId=facility, policyVersion=body.policyVersion, priceP=body.priceP,
                         quotedExpiresAt=body.quotedExpiresAt, receipt=receipt)
    records.append(record)
    data[COINS] = pay_cost(data[COINS], body.priceP)
    return receipt


def sale_quote(key, count):
    policy = policies()["guild-material-prices"]
    limit = policy["maximumQuantity"]
    if group(key) == item_codes.REFINED_STOCK:
        policy = policies()["refined-material-prices"]
    unit = policy["prices"].get(key)
    require(unit and 1 <= count <= limit, rule_codes.GUILD_SALE_REJECTED, "매입 품목과 거래 수량을 확인하세요.")
    return dict(policyVersion=policy[POLICY_VERSION], materialId=key, quantity=count, unitPriceP=unit,
                totalPriceP=unit * count, maximumQuantity=limit)


def materials(data):
    policy = policies()["guild-material-prices"]
    items = []
    unavailable = []
    for stock in (item_codes.RAW_STOCK, item_codes.REFINED_STOCK):
        definitions = catalog()[stock]
        for key, count_in_bag in sorted(data.get(stock, {}).items()):
            if count_in_bag <= 0 or key not in definitions:
                continue
            count = raw_stock.available(data, key, stock)
            entry = dict(materialId=key, quantity=count, nameTranslations=names(definitions[key]))
            if stock == item_codes.RAW_STOCK and story_regions.is_world_player(data):
                entry.update(rawBatches=raw_stock.batches(data, key), totalQuantity=count_in_bag)
                if count == 0:
                    unavailable.append(entry)
                    continue
            if count > 0:
                entry.update(unitPriceP=sale_quote(key, 1)["unitPriceP"])
                items.append(entry)
    result = dict(playerVersion=data["version"], policyVersion=policy[POLICY_VERSION],
                  maximumQuantity=policy["maximumQuantity"], items=sorted(items, key=lambda r: r["materialId"]))
    if unavailable:
        result.update(unavailableMaterials=unavailable)
    return result


def sell(db, player, facility, body, now, digest):
    q = sale_quote(body.materialId, body.quantity)
    require(q["policyVersion"] == body.policyVersion and q["unitPriceP"] == body.unitPriceP,
            rule_codes.STATE_CHANGED, "매입가를 확인하세요.")
    data = player["data"]
    stock = group(body.materialId)
    if body.rawBatch is None:
        debit(data, stock, body.materialId, body.quantity)
    else:
        selected = body.rawBatch
        require(stock == item_codes.RAW_STOCK and story_regions.is_world_player(data),
                rule_codes.GUILD_SALE_REJECTED, "월드 원물만 배치를 지정할 수 있습니다.")
        try:
            raw_stock.consume_selected(data, body.materialId, body.quantity, batch_id=selected.batchId,
                                       version=selected.version, source=selected.source)
        except ValueError:
            require(False, rule_codes.STATE_CHANGED, "판매할 원물 배치를 다시 확인하세요.")
        q.update(rawBatch=selected.model_dump())
    data[COINS] = apply_currency_reward(data[COINS], q["totalPriceP"])
    rid = str(body.requestId)
    receipt = dict(saleId=str(uuid4()), requestId=rid, facilityId=facility, completedAt=now, **q)
    row = db.execute("""INSERT INTO game.guild_material_sales
        (id,owner_player_id,request_id,request_hash,receipt,created_at) VALUES (%s,%s,%s,%s,%s,%s)
        ON CONFLICT (owner_player_id,request_id) DO NOTHING RETURNING id""",
        (receipt["saleId"], player["id"], rid, digest, Jsonb(receipt), now)).fetchone()
    require(row, rule_codes.IDEMPOTENCY_CONFLICT, "이미 처리된 판매 요청입니다.")
    return receipt


RAW_STOCK = item_codes.RAW_STOCK
REFINED_STOCK = item_codes.REFINED_STOCK
REFINED_PRICES = "refined-material-prices"
INSUFFICIENT_MATERIALS = rule_codes.INSUFFICIENT_ITEMS
INSUFFICIENT_PERMIT_VALUE = "INSUFFICIENT_PERMIT_VALUE"


def permit_unit_value(key):
    """발급 화면과 결제에서 같은 단가를 사용한다. 가격이 없는 품목은 납부할 수 없다."""
    stock = group(key)
    spec = catalog()[stock].get(key)
    if not spec:
        return None
    if stock == RAW_STOCK:
        value = spec.get("valueP")
    else:
        value = policies()[REFINED_PRICES]["prices"].get(key)
    return value if type(value) is int and value > 0 else None


def permit_payment_options(field, data):
    """경비센터에 도착한 플레이어에게만 현재 보유한 납부 가능 재료를 표시한다."""
    center = next((entry for entry in field.get("view", {}).get("guardCenters", ())
                   if entry["position"] == data.get("position")), None)
    if not center:
        return None
    materials = []
    for stock in (RAW_STOCK, REFINED_STOCK):
        for key in sorted(data.get(stock, {})):
            count = raw_stock.available(data, key, stock)
            if count <= 0 or group(key) != stock:
                continue
            value = permit_unit_value(key)
            if value is not None:
                materials.append(dict(id=key, quantity=count, unitValueP=value,
                                      nameTranslations=names(catalog()[stock][key])))
    return dict(guardCenterId=center["id"], priceP=field["policy"]["issuancePriceP"], materials=materials)


def barter(data, payment, price):
    require(data["coins"] >= payment.cashP, rule_codes.INSUFFICIENT_COINS, "현금이 부족합니다.")
    total = payment.cashP
    for key, count in payment.materials.items():
        value = permit_unit_value(key)
        require(value is not None and raw_stock.available(data, key, group(key)) >= count,
                INSUFFICIENT_MATERIALS, "납부 재료를 확인하세요.")
        total += value * count
    require(total >= price, INSUFFICIENT_PERMIT_VALUE, "현금과 재료의 합산 가치가 부족합니다.")
    return payment.model_dump()


def card_info(data, key, spec):
    return dict(cardId=key, definitionVersion=spec["version"], nameTranslations=names(spec),
                grantsSkill=spec["grantsSkill"], literacyRequired=spec["literacyRequired"],
                learned=learned_card_subject(data, spec["grantsSkill"]))


def bookshop(db, player, facility, now):
    city = facilities()[facility]["cityId"]
    data = player["data"]
    require(any(r["playerId"] == player["id"] and r["cityId"] == city and r["source"] in ("initial", "purchase")
                and r["startsAt"] <= now < r["expiresAt"] for r in data.get("citizenships", [])),
            rule_codes.BOOKSHOP_ACCESS_REQUIRED, "현지 시민권을 확인하세요.")
    rate = city_rate(db, city, now)
    return [dict(card_info(data, key, spec), owned=key in data.get("skillCards", {}),
                 priceP=scale_amount_nearest(spec[CARD_PRICE], rate))
            for key, spec in cards().items() if not spec.get("purchaseFacilityIds") or facility in spec["purchaseFacilityIds"]]


def card_list(data):
    return dict(playerVersion=data["version"], cards=[
        dict(card_info(data, key, row["definitionSnapshot"]), currentLiteracy=data["skills"].get("literacy", 0),
             acquiredAt=row["acquiredAt"], source=row["source"], storage="ACCOUNT", expiresAt=None)
        for key, row in data.get("skillCards", {}).items()])


def card_command(db, player, body, key, facility, now):
    data = player["data"]
    rid = str(body.requestId)
    receipts = data.setdefault(CARD_RECEIPTS, {})
    require(rid not in receipts, rule_codes.IDEMPOTENCY_CONFLICT, "이미 처리한 카드 요청입니다.")
    owned = data.setdefault("skillCards", {})
    command = dict(kind="purchase" if facility else "use", cardId=key)
    if facility:
        entry = next((e for e in bookshop(db, player, facility, now) if e["cardId"] == key), None)
        require(entry, rule_codes.SKILL_CARD_NOT_SOLD, "이 서점에서 판매하지 않는 지식 카드입니다.")
        require(not entry["learned"], rule_codes.SKILL_ALREADY_LEARNED, "이미 습득한 지식입니다.")
        require(not entry["owned"], rule_codes.SKILL_CARD_ALREADY_OWNED, "이미 보관 중인 지식 카드입니다.")
        require((entry["definitionVersion"], entry["priceP"]) == (body.definitionVersion, body.priceP),
                rule_codes.STATE_CHANGED, "지식 카드 가격과 버전을 확인하세요.")
        require(data["coins"] >= body.priceP, rule_codes.SKILL_CARD_MONEY_REQUIRED, "잔액이 부족합니다.")
        command.update(facilityId=facility, definitionVersion=body.definitionVersion, priceP=body.priceP)
        owned[key] = dict(source="purchase", sourceId=rid, acquiredAt=now, definitionSnapshot=cards()[key])
        data[COINS] = pay_cost(data[COINS], body.priceP)
        result = dict(cardId=key, priceP=body.priceP, storage="ACCOUNT", expiresAt=None)
    else:
        require(key in owned, rule_codes.SKILL_CARD_NOT_OWNED, "보유한 지식 카드를 선택하세요.")
        spec = owned[key]["definitionSnapshot"]
        skill = spec["grantsSkill"]
        require(not learned_card_subject(data, skill), rule_codes.SKILL_ALREADY_LEARNED, "이미 습득한 지식입니다.")
        require(data["skills"].get("literacy", 0) >= spec["literacyRequired"],
                rule_codes.SKILL_CARD_LITERACY_REQUIRED, "문해 레벨이 부족합니다.")
        level = trace_story.card_level(data, key, owned[key])
        grant_skill(data, skill, level, card_use=(player.get("id"), rid, key, spec.get(VERSION)))
        del owned[key]
        result = dict(cardId=key, skillId=skill, level=level)
    receipts[rid] = dict(requestId=rid, command=command, result=result, completedAt=now)
    if not facility and rid in data.get(OPPORTUNITIES, {}):
        receipts[rid][GUIDE] = dict(data[OPPORTUNITIES][rid])
    return receipts[rid]
