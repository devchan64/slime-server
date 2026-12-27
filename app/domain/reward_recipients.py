"""파티 보상 수령 주체. 길드 대여 보상은 개인 계정에 입금하지 않는다."""
from typing import Literal, get_args

RecipientKind = Literal["account", "guild"]
ACCOUNT, GUILD = get_args(RecipientKind)
