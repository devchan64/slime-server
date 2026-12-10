"""서버가 확정한 화폐 보상을 현재 잔고에 반영한다."""


def apply_currency_reward(current_balance, reward_amount):
    if type(current_balance) is not int or current_balance < 0:
        raise ValueError("보상 수령 잔고는 음수가 아닌 정수여야 합니다.")
    if type(reward_amount) is not int or reward_amount < 0:
        raise ValueError("보상 금액은 음수가 아닌 정수여야 합니다.")
    return current_balance + reward_amount
