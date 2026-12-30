"""월드 참가자의 태세는 전투 사본에만 저장한다. 스킬 피해는 보정하지 않는다."""
from app.domain import world_drops
from app.domain.action_points import AP

ACTION = "STANCE"
STANCE = "stance"
CONTINUING = "continuingTurn"
COST = 1
NEUTRAL = "neutral"
OFFENSE = "offense"
DEFENSE = "defense"
OUTGOING = {NEUTRAL: 100, OFFENSE: 120, DEFENSE: 90}
INCOMING = {NEUTRAL: 100, OFFENSE: 110, DEFENSE: 80}


def can_switch(battle, actor, choice):
    return (world_drops.FINISHES in battle and not battle.get(CONTINUING)
            and actor.get(AP, 0) >= COST and choice in OUTGOING
            and choice != actor.get(STANCE, NEUTRAL))


def basic_damage(source, target, maximum, *, preserve=False):
    """방어 처리 후 두 배율을 함께 적용한다. 공격 태세로 받는 피해만 올림한다."""
    if maximum <= 0:
        return 0
    receiving = target.get(STANCE, NEUTRAL)
    product = maximum * OUTGOING[source.get(STANCE, NEUTRAL)] * INCOMING[receiving]
    adjusted = max(1, (product + (9999 if receiving == OFFENSE else 0)) // 10000)
    return world_drops.preserve_damage(adjusted) if preserve else adjusted
