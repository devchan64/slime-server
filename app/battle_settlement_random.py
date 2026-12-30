"""월드 정산의 각 단계는 전투 시작 때 저장한 비공개 시드에서 독립적으로 재생한다."""

from collections.abc import Callable

from slime_engine.simulation import movement_roll

from app.battle_damage import DAMAGE_RANDOM, SEED
from app.domain import world_drops

LOOT = "world-loot"
SUPPORT = "world-support"
ESCAPE_HEALTH = "world-escape-health"


def settlement_draw(battle: dict, stage: str, fallback: Callable[[int], int], *, player_id: str = "") -> Callable[[int], int]:
    """단계 시작 때 한 번 생성한다. 트랜잭션 재시도는 첫 순번부터 같은 입력을 다시 추첨한다."""
    if world_drops.FINISHES not in battle:
        return fallback
    seed = f"{stage}:{player_id}:{battle[DAMAGE_RANDOM][SEED]}"
    counter = 0

    def draw(scale: int) -> int:
        nonlocal counter
        result, counter = movement_roll(seed, counter, scale)
        return result

    return draw
