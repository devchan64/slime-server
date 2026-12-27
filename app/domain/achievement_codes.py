"""업적 정의와 지급 원장이 공유하는 발생 조건, 누적 범위와 반복 주기."""
from typing import Literal, get_args

AchievementEvent = Literal["battle_win", "event_completed", "daily_login", "species_hunt", "skill_use"]
BATTLE_WIN, EVENT_COMPLETED, DAILY_LOGIN, SPECIES_HUNT, SKILL_USE = get_args(AchievementEvent)

AchievementScope = Literal["GENERAL", "SEASONAL"]
GENERAL, SEASONAL = get_args(AchievementScope)

RepeatPolicy = Literal["ONCE", "DAILY"]
ONCE, DAILY = get_args(RepeatPolicy)

INITIAL_SEASON = "initial"
NEW_LIFE = "new_life"
