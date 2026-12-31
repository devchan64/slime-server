"""이슬온 공방에서 정제수 1개(100mL)를 별도 판매한다. 제작 견적은 구매를 실행하지 않는다."""
from app import rule_codes
from app.application.world_access import require_current_world
from app.domain import raw_stock, story_regions
from app.domain.rewards import COINS, pay_cost
from app.rule_errors import require

WATER_MATERIAL_ID = "clean-water"
WATER_COUNTER_ID = "iseulon-workshop"
WATER_UNIT_PRICE = 2
WATER_PRICE_VERSION = 1
WATER_PURCHASE_PATH = "/water-purchases"
WATER_PURCHASE_SOURCE = "workshopPurchase"


def water_offer(player, facility):
    data = player["data"]
    if facility != WATER_COUNTER_ID or not story_regions.is_world_player(data):
        return None
    return dict(materialId=WATER_MATERIAL_ID, unitPriceP=WATER_UNIT_PRICE, policyVersion=WATER_PRICE_VERSION,
                playerVersion=data["version"], availableQuantity=raw_stock.available(data, WATER_MATERIAL_ID),
                ownedCoins=data[COINS])


def purchase_water(player, facility, body):
    """공방 방문과 명령 중복 검사를 마친 트랜잭션에서 결제와 재고 지급을 함께 처리한다."""
    require_current_world(player)
    offer = water_offer(player, facility)
    require(offer, rule_codes.FACILITY_ACCESS_REQUIRED, "이슬온 공방에서 정제수를 구매하세요.", 403)
    require(body.unitPriceP == WATER_UNIT_PRICE and body.policyVersion == WATER_PRICE_VERSION,
            rule_codes.STATE_CHANGED, "정제수 가격을 다시 확인하세요.")
    data = player["data"]
    cost = WATER_UNIT_PRICE * body.quantity
    require(data[COINS] >= cost, rule_codes.INSUFFICIENT_COINS, "정제수 구입 비용이 부족합니다.")
    data[COINS] = pay_cost(data[COINS], cost)
    raw_stock.credit(data, WATER_MATERIAL_ID, body.quantity, WATER_PURCHASE_SOURCE, str(body.requestId))
    return dict(materialId=WATER_MATERIAL_ID, quantity=body.quantity, costP=cost, unitPriceP=WATER_UNIT_PRICE,
                policyVersion=WATER_PRICE_VERSION, remainingCoins=data[COINS])
