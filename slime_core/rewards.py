"""서버가 확정한 금액과 재고 수량. 결제 오류 문구는 각 명령이 결정한다."""

COINS = "coins"


def is_balance(value: int) -> bool:
    return type(value) is int and value >= 0


def can_consume(available: int, quantity: int) -> bool:
    """재료는 한 개 이상 소진한다. 무료 결제와 달리 0개 소진은 허용하지 않는다."""
    return is_balance(available) and type(quantity) is int and 0 < quantity <= available


def pay_cost(balance: int, cost: int) -> int:
    """견적과 구매 가능 여부를 확인한 후 호출한다. 손상된 잔고는 저장하지 않는다."""
    if not is_balance(balance) or not is_balance(cost) or cost > balance:
        raise ValueError("잔고와 결제 금액을 확인하세요.")
    return balance - cost


def apply_currency_reward(current_balance, reward_amount):
    if not is_balance(current_balance):
        raise ValueError("보상 수령 잔고는 음수가 아닌 정수여야 합니다.")
    if not is_balance(reward_amount):
        raise ValueError("보상 금액은 음수가 아닌 정수여야 합니다.")
    return current_balance + reward_amount
