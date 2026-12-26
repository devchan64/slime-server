"""기존 호출 경로를 유지한다. 새 코드는 소유 모듈에서 직접 가져온다."""

from app.domain.rewards import (
    COINS as COINS,
    is_balance as is_balance,
    can_consume as can_consume,
    pay_cost as pay_cost,
    apply_currency_reward as apply_currency_reward,
)
