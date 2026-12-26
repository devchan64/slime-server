"""고정구와 다음 행동 예고는 전투 사본에만 남긴다."""
from slime_engine.targeting import in_attack_range
from app.domain.battle_footprint import POSITION, UNITS
from app.domain.battle_stats import HP, MAX_HP

WARD = "ward"
TELEGRAPH = "telegraph"
DANGER = "dangerCells"
ATTACK_RANGE = "attackRange"
MOTION = "attackMotion"
MELEE = "melee"
WARD_DEFENSE = 2
SWARM = "swarm"


def configure(unit, enemy):
    for key in (WARD, TELEGRAPH, MOTION, SWARM):
        if key in enemy:
            unit[key] = enemy[key]


def protected(battle, target):
    return (target.get(TELEGRAPH) and not target.get(WARD)
            and any(unit.get(WARD) and not unit.get(SWARM) and unit[HP] for unit in battle[UNITS]))


def release_ward(battle, target):
    """보스가 쓰러지면 방어용 고정구만 해제한다. 독립된 군집 연결은 직접 파괴해야 한다."""
    if target.get(TELEGRAPH) and not target[HP]:
        target.pop(DANGER, None)
        if target.get(WARD):
            return
        for unit in battle[UNITS]:
            if unit.get(WARD) and not unit.get(SWARM):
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


def absorb(actor, lost_hp):
    """군집 연결이 예고한 칸을 맞히면 상대가 실제 잃은 체력의 절반을 돌려받는다."""
    if actor.get(SWARM) and actor[HP]:
        actor[HP] = min(actor[MAX_HP], actor[HP] + lost_hp // 2)
