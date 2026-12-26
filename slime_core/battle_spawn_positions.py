"""기존 호출 경로를 유지한다. 새 코드는 소유 모듈에서 직접 가져온다."""

from slime_engine.spawn import (
    deepcopy as deepcopy,
    SystemRandom as SystemRandom,
    BATTLE_POSITION_RANDOMIZER as BATTLE_POSITION_RANDOMIZER,
    select_battle_positions as select_battle_positions,
)
