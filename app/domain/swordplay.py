"""신규 전투용 검술 규칙. 저장된 전투에는 개시 시 확정한 동작과 위력만 사용한다."""

from slime_engine.battle_actions import expire_reactions, action_power, adjacent_cells, perpendicular_pair
from slime_engine.targeting import MAXIMUM_RANGE, MINIMUM_RANGE
from slime_engine.spawn import SIDE

from app.domain.action_points import AP_COST
from app.domain.battle_footprint import ID, POSITION, UNITS
from app.domain.battle_skills import (
    CONFIRMED_SKILL, EFFECT, NAME, PHYSICAL_DAMAGE, REQUIRED_LEVEL, REQUIRES_FEEDING_ANATOMY, SKILL_ID, STATUS,
)
from app.domain.battle_stats import (
    CATEGORY, DURABILITY, LONGSWORD_TECHNIQUE, PHYSICAL_ACTIVITY, SLOTS,
    DRAIN, EQUIPMENT, GUARDING, HP, LONGSWORD, MAIN_HAND, POWER, REQUIRED_EQUIPMENT,
)

SWORD_ATTACK = 'swordAttack'
EXTRA_HITS = 'pendingSwordHits'
CUT = 'longsword_cut'
BODY_GUARD = 'physical_guard'
SWORD_GUARD = 'longsword_guard'
THRUST = 'longsword_thrust'
PARRY = 'longsword_parry'
DOUBLE = 'longsword_turn_cut'
DISENGAGE = 'longsword_disengage'
POINT = 'longsword_point'
DEFEND = 'skill_guard'
REACTION = 'sword_reaction'
GUARDS = (SWORD_GUARD, BODY_GUARD)
FINISHERS = (*GUARDS, PARRY, POINT)
POLICY = 'skillDefenseVersion'
ACTIVE_GUARD = 'activeGuardId'
REST_AFTER_PARRY = 'restAfterParry'
PARRY_RECOVERY = 'parryRecovery'
PARRY_TARGET = 'parryTargetId'
WATCH_CELL = 'watchCell'
WATCH_MISSED = 'watchMissed'
STOPPED = 'movementLocked'
ACTIONS_FIELD = 'battleSkillActions'
GUARD_LIMITS = {BODY_GUARD: 4500, SWORD_GUARD: 6500}
GROWTH = 'growthBasisPoints'
CAP = 'powerCapBasisPoints'
BYPASS_GUARD = 'bypassGuard'


def definition(name, level, cost, power, *, reach=1, effect=PHYSICAL_DAMAGE, sword=True):
    return {
        NAME: name, SKILL_ID: LONGSWORD_TECHNIQUE if sword else PHYSICAL_ACTIVITY,
        REQUIRED_LEVEL: level, AP_COST: cost, POWER: power, MINIMUM_RANGE: reach, MAXIMUM_RANGE: reach,
        STATUS: CONFIRMED_SKILL, EFFECT: effect, DRAIN: 0, REQUIRES_FEEDING_ANATOMY: False,
        REQUIRED_EQUIPMENT: LONGSWORD if sword else None,
        GROWTH: 50 if effect == DEFEND else power // 100,
    }


# 편집 원장 v2의 예전 검술은 기존 전투 사본에만 남긴다.
TECHNIQUES = {
    CUT: definition('베기', 1, 3, 11000),
    BODY_GUARD: definition('신체활동 방어', 1, 1, 3000, reach=0, effect=DEFEND, sword=False),
    SWORD_GUARD: definition('롱소드 방어', 2, 1, 5000, reach=0, effect=DEFEND),
    THRUST: definition('지르기', 3, 3, 8000, reach=2),
    PARRY: definition('흘리기', 6, 3, 7500, effect=REACTION),
    DOUBLE: definition('돌려베기', 9, 4, 7500),
    DISENGAGE: definition('칼 빼어 베기', 12, 4, 9500),
    POINT: definition('검끝 겨누기', 16, 4, 9000, effect=REACTION),
}


def current_actions(published):
    other = {key: entry for key, entry in published.items() if entry[SKILL_ID] != LONGSWORD_TECHNIQUE}
    for key, definition in TECHNIQUES.items():
        other[key] = definition.copy()
        if key == PARRY:
            other[key][REST_AFTER_PARRY] = True
        if key == DISENGAGE:
            other[key][BYPASS_GUARD] = True
        if key in GUARD_LIMITS:
            other[key][CAP] = GUARD_LIMITS[key]
    return other


def trained(action, level):
    result = action.copy()
    result[POWER] = action_power(action[POWER], level - action[REQUIRED_LEVEL],
                                 action.get(GROWTH, 0), action.get(CAP))
    return result


def armed(unit):
    weapon = unit.get(EQUIPMENT, {}).get(SLOTS, {}).get(MAIN_HAND)
    return bool(weapon and weapon.get(CATEGORY) == LONGSWORD and weapon.get(DURABILITY, 0) > 0)


def preferred_guard(unit):
    for key in GUARDS:
        if key in unit.get(ACTIONS_FIELD, {}) and (key != SWORD_GUARD or armed(unit)):
            return key


def guard_value(unit):
    """구 전투와 호위 방어의 불리언은 유지하고 스킬 방어에만 감소율을 쓴다."""
    if not unit.get(GUARDING):
        return False
    key = unit.get(ACTIVE_GUARD)
    if key == SWORD_GUARD and not armed(unit):
        return False
    if key in GUARDS:
        return unit[ACTIONS_FIELD][key][POWER]
    return True


def activate_guard(unit, key):
    unit[GUARDING] = True
    unit[ACTIVE_GUARD] = key


def expire(unit):
    # 요격이 발동하면 WATCH_CELL은 이미 소모됐다. 빗나간 다음 턴에는 기본 AI가 직접 접근한다.
    if WATCH_CELL in unit:
        unit[WATCH_MISSED] = True
    else:
        unit.pop(WATCH_MISSED, None)
    expire_reactions(unit, (PARRY_TARGET, WATCH_CELL, STOPPED), (PARRY_RECOVERY,))
    if unit.pop(ACTIVE_GUARD, None):
        unit.pop(GUARDING, None)


def second_targets(battle, actor, first):
    """두 대상은 행동자를 중심으로 직각이어야 한다."""
    return [unit for unit in battle[UNITS] if unit[HP] and unit[SIDE] != actor[SIDE]
            and perpendicular_pair(actor[POSITION], first[POSITION], unit[POSITION])]


def neighboring_cells(actor):
    return adjacent_cells(actor[POSITION])
