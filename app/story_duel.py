"""세르크의 고정구와 다음 행동 예고는 전투 사본에만 남긴다."""
from slime_engine.targeting import in_attack_range
from app.domain.battle_footprint import POSITION, UNITS
from app.domain.battle_stats import HP

WARD = "ward"
TELEGRAPH = "telegraph"
DANGER = "dangerCells"
ATTACK_RANGE = "attackRange"
MOTION = "attackMotion"
MELEE = "melee"
WARD_DEFENSE = 2


def configure(unit, enemy):
    for key in (WARD, TELEGRAPH, MOTION):
        if key in enemy:
            unit[key] = enemy[key]


def protected(battle, target):
    return target.get(TELEGRAPH) and any(unit.get(WARD) and unit[HP] for unit in battle[UNITS])


def release_ward(battle, target):
    """고정구가 남아도 세르크를 쓰러뜨리면 즉시 승리한다."""
    if target.get(TELEGRAPH) and not target[HP]:
        target.pop(DANGER, None)
        for unit in battle[UNITS]:
            if unit.get(WARD):
                unit[HP] = 0


def prepare_swing(actor, targets):
    """행동을 마칠 때만 다음 타격 위치를 고정한다. 이동하거나 밀려나면 빗나갈 수 있다."""
    actor[DANGER] = [
        dict(unit[POSITION]) for unit in targets
        if unit[HP] and in_attack_range(actor, actor[POSITION], unit)
    ]


def threatened_targets(actor, targets):
    return [unit for unit in targets if unit[POSITION] in actor.get(DANGER, ())
            and unit[HP] and in_attack_range(actor, actor[POSITION], unit)]
