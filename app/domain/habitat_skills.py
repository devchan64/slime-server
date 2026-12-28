"""사냥터 몬스터의 일회성 기술은 전투 개체에만 남긴다."""
from slime_engine.geometry import grid_distance

from .battle_footprint import APPEARANCE, POSITION
from .battle_stats import HP

ROCK_MOUSE = "stone-ear-vole"
MARSH_WEASEL = "reed-weasel"
HIDE = "rock-crevice"
SPLASH = "mud-splash"
USED = "habitatSkillUsed"
HIDDEN = "creviceCover"
MUDDY = "mudObscured"
MISS_DENOMINATOR = 4
COVER_DIVISOR = 2


def begin_action(actor: dict, opponents: list[dict]) -> tuple[str, dict] | None:
    """접근 후 한 행동을 통째로 쓴다. 다음 행동 전까지 피격되지 않은 엄폐도 만료한다."""
    actor.pop(HIDDEN, None)
    species = actor.get(APPEARANCE)
    if species not in (ROCK_MOUSE, MARSH_WEASEL) or actor.get(USED) or not actor[HP]:
        return None
    for target in opponents:
        if not target[HP] or grid_distance(actor[POSITION], target[POSITION]) != 1:
            continue
        if species == ROCK_MOUSE:
            actor[USED] = HIDE
            actor[HIDDEN] = True
            return HIDE, actor
        if not target.get(MUDDY):
            actor[USED] = SPLASH
            target[MUDDY] = True
            return SPLASH, target
    return None
