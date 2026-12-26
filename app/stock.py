"""수량형 재고에서만 쓰는 차감 규칙."""

from app import rule_codes
from app.rule_errors import require
from slime_core.rewards import can_consume


def debit(data: dict, group: str, key: str, count: int) -> None:
    stock = data.get(group, {})
    require(
        can_consume(stock.get(key, 0), count), rule_codes.INSUFFICIENT_ITEMS, "재료 또는 소모품이 부족합니다."
    )
    stock[key] -= count
    if not stock[key]:
        del stock[key]
