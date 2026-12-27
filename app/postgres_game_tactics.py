"""플레이어와 대여 동료의 전투 시작 AP와 장착 스킬을 고정한다."""
from app.domain import game_states
from copy import deepcopy

from app.combat_stats import CATEGORY, DURABILITY, PHYSICAL_ACTIVITY, SKILLS, SLOTS
from app.domain import battle_priorities
from app.domain.battle_skills import (
    ACTIONS, BATTLE_SKILL_EFFECTS, CONFIRMED_SKILL, DAMAGE_EFFECTS, DEFENSE_RATE as DEFENSE_RATE, EFFECT, MAGIC_DAMAGE, defense_rate,
    PHYSICAL_DAMAGE, PHYSICAL_DRAIN as PHYSICAL_DRAIN, REQUIRED_LEVEL, REQUIRES_FEEDING_ANATOMY, SKILL_ID, STATUS,
)
from app.domain.battle_stats import (
    BODY, EQUIPMENT, MAIN_HAND, REQUIRED_EQUIPMENT,
    ATTACK_VALUE, DEFENSE_VALUE, GUARDING, SPIRIT, hit_damage,
    DRAIN, HEALING, HP, POWER, effective_healing, health_ratio, exact_hp as exact_hp, heal as heal, healing_power,
)
from slime_engine.health import damage_loss
from slime_engine.spawn import SIDE
from slime_engine.costs import BASIS_POINTS, maximum_ap, scale_amount
from app import story_duel
from app.guard_links import (
    PROTECT, RALLY, SWAP, adjacent as adjacent, hit_target as hit_target,
    release_broken_links as release_broken_links,
)

from fractions import Fraction
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.battle_damage import roll_attack_damage
from app.postgres_game_inventory import DEFINITION_ID, DEFINITION_VERSION, INSTANCE_ID, WEIGHT_GRAMS, catalog
from app.domain.battle_footprint import ID, UNITS, size_rank
from app.postgres_game_movement import ALLY, BATTLEFIELD, POSITION, occupied
from slime_engine.geometry import cardinal_step, distance, grid_distance, point, within_range
from slime_engine.targeting import (
    PROTECTED_BY_ID, PROTECTING_ID, RecoveryChoice, SkillTarget, preferred_recovery, preferred_skill_target, skill_range,
)
from slime_engine.battle_routes import advance_unit
from app.domain.action_points import (
    ACTION_POINTS, AP, AP_COST, AP_PER_ATTRIBUTE_POINT, GRAMS_PER_AP, MAX_AP, MINIMUM_EFFECTIVE_AP,
    RECOVERY_PENALTY, next_turn_ap as next_turn_ap,
)
from app.domain.player_precision import (
    ATTRIBUTES, ATTRIBUTE_POINT_FRACTION_SCALE, SPIRIT_ATTRIBUTE, read_attribute_hundredths,
)


HARASSING_CUT = "longsword_harassing_cut"
PUSH_KICK = "longsword_push_kick"
EFFECTIVE_MAX_AP = "effectiveMaxAp"
LEGACY_WEIGHTS = "legacyWeights"
AUTOMATIC_PATTERN_RULE_LIMIT = 10
ALWAYS = "ALWAYS"
SELF_HP = "SELF_HP"
ALLY_HP = "ALLY_HP"
CONDITION = "condition"
HP_PERCENT = "hpPercent"
ACTION_ID = "actionId"
TARGET_ID = "targetId"
HALF_HEALTH = Fraction(1, 2)


class AutomaticBattleRule(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', frozen=True)
    condition: Literal['ALWAYS', 'SELF_HP', 'ALLY_HP']
    hpPercent: Annotated[int, Field(ge=1, le=100)] | None = None
    action: Literal['ATTACK', 'SKILL', 'APPROACH', 'END_TURN']
    actionId: str | None = None

    @field_validator('actionId', mode='before')
    @classmethod
    def normalize_pattern_action(cls, value):
        return {
            "two_hand_cut": "longsword_cut",
            "two_hand_sweep": "longsword_sweep",
            "two_hand_crushing_cut": "longsword_crushing_cut",
        }.get(value, value) if isinstance(value, str) else value

    @model_validator(mode='after')
    def validate_pattern_rule(self):
        if (self.condition == ALWAYS) != (self.hpPercent is None):
            raise ValueError('HP 조건에만 1~100의 비율이 필요합니다.')
        if (self.action == game_states.ACTION_SKILL) != (self.actionId is not None):
            raise ValueError('스킬 행동에만 액션 ID가 필요합니다.')
        if self.actionId is not None and self.actionId not in catalog()['actions']:
            raise ValueError('등록되지 않은 자동전투 스킬 액션입니다.')
        return self


class AutomaticBattlePattern(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', frozen=True)
    version: Annotated[int, Field(ge=1, le=1)]
    rules: Annotated[list[AutomaticBattleRule], Field(min_length=1, max_length=AUTOMATIC_PATTERN_RULE_LIMIT)]

    @model_validator(mode='after')
    def validate_pattern_termination(self):
        if self.rules[-1].condition != ALWAYS or self.rules[-1].action != game_states.ACTION_END_TURN:
            raise ValueError('마지막 규칙은 항상 턴 종료여야 합니다.')
        return self


SKILL_ACTIONS = "battleSkillActions"
FEEDING_ANATOMY = "feedingAnatomy"
ADJACENT_POWER = "adjacentPowerBasisPoints"
SPEARMANSHIP = "spearmanship"
AUTOMATIC_PATTERN = "automaticPattern"
GUILD_THRUST = "spear_thrust"


def equip_guild_novice(unit):
    """길드에서 빌린 초보자 전용이다. 플레이어의 습득 목록에는 넣지 않는다."""
    action = dict(name="창 찌르기", skillId=SPEARMANSHIP, requiredLevel=1, apCost=3,
                  effect=PHYSICAL_DAMAGE, minimumRange=1, maximumRange=2,
                  powerBasisPoints=BASIS_POINTS, adjacentPowerBasisPoints=BASIS_POINTS // 2,
                  defenseBasisPoints=BASIS_POINTS, drainBasisPoints=0, status=CONFIRMED_SKILL,
                  requiredEquipment=None, requiresFeedingAnatomy=False)
    unit.update(basicAttackAvailable=False, range=list(skill_range(action)), battleSkillActions={GUILD_THRUST: action})
    unit.pop(AUTOMATIC_PATTERN, None)


def guild_spear(unit):
    return (unit.get("sourceKind") == game_states.LOAN_GUILD and unit.get("side") == game_states.ALLY_SIDE
            and unit["id"].startswith("loan:") and unit.get("owner") == unit["id"]
            and GUILD_THRUST in unit.get("battleSkillActions", {}))


def _equipped_weight_grams(slots: dict, rules: dict) -> int:
    """여러 슬롯에 걸친 장비는 한 번만 센다. 무게가 없는 이전 장비는 정의 버전으로 조회한다."""
    weights = {}
    for slot, entry in slots.items():
        if not entry:
            continue
        weight = entry.get(WEIGHT_GRAMS)
        if weight is None:
            definition = (entry.get(DEFINITION_ID), entry.get(DEFINITION_VERSION))
            weight = rules[LEGACY_WEIGHTS].get(definition, 0)
        weights[entry.get(INSTANCE_ID, slot)] = weight
    return sum(weights.values())


def _spirit_hundredths(data: dict) -> int:
    if SPIRIT_ATTRIBUTE not in data[ATTRIBUTES]:
        return ATTRIBUTE_POINT_FRACTION_SCALE
    return read_attribute_hundredths(data, SPIRIT_ATTRIBUTE)


def equipment_ap_summary(data: dict, slots: dict, rules: dict) -> dict:
    """전투와 장착 미리보기에서 동일한 중량 감점과 최소 AP를 적용한다."""
    spirit = _spirit_hundredths(data)
    skills = data.get(SKILLS, {})
    ap_rules = rules[ACTION_POINTS]
    weight = _equipped_weight_grams(slots, rules)
    parameters = dict(
        attribute_units=read_attribute_hundredths(data, BODY) + spirit,
        base_ap=1 + skills.get(PHYSICAL_ACTIVITY, 0),
        units_per_point=ATTRIBUTE_POINT_FRACTION_SCALE,
        grams_per_ap=ap_rules[GRAMS_PER_AP],
        gain_per_point=ap_rules.get(AP_PER_ATTRIBUTE_POINT, 1),
    )
    base = maximum_ap(weight_grams=0, **parameters)
    minimum = ap_rules.get(MINIMUM_EFFECTIVE_AP, 0)
    effective = maximum_ap(weight_grams=weight, minimum_ap=minimum, **parameters)
    return dict(policyVersion=1, totalWeightG=weight, baseMaxAp=base,
                penaltyAp=weight // ap_rules[GRAMS_PER_AP], effectiveMaxAp=effective,
                minimumEffectiveAp=minimum)


def capture_tactics(unit: dict, data: dict) -> None:
    """전투 시작 시점의 AP와 스킬을 유닛에 고정한다. 영성이 없는 기록은 1점으로 본다."""
    rules = catalog()
    spirit = _spirit_hundredths(data)
    skills = data.get(SKILLS, {})
    maximum = equipment_ap_summary(data, unit[EQUIPMENT][SLOTS], rules)[EFFECTIVE_MAX_AP]
    loadout = data.get("battleSkillLoadout", [])
    actions = {
        key: deepcopy(action)
        for key, action in rules[ACTIONS].items()
        if action[STATUS] == CONFIRMED_SKILL
        and action[SKILL_ID] in loadout
        and skills.get(action[SKILL_ID], 0) >= action[REQUIRED_LEVEL]
        and action[EFFECT] in BATTLE_SKILL_EFFECTS
        and (not action[REQUIRES_FEEDING_ANATOMY] or data.get(FEEDING_ANATOMY) is True)
    }
    if FEEDING_ANATOMY in data:
        unit[FEEDING_ANATOMY] = data[FEEDING_ANATOMY]
    unit.update(ap=maximum, maxAp=maximum, spiritHundredths=spirit, battleSkillActions=actions)


def health_threshold(rule: dict) -> Fraction:
    return Fraction(rule[HP_PERCENT], 100)


def automatic_healing(
    battle: dict, actor: dict, allies: list[dict], skills: dict[str, dict],
) -> RecoveryChoice | None:
    """체력이 절반 이하인 아군의 회복 후보만 평가한다. AP와 체력은 실행 시 변경한다."""
    choices = []
    for key, skill in skills.items():
        if skill[EFFECT] != HEALING:
            continue
        for unit in allies:
            if health_ratio(unit) > HALF_HEALTH:
                continue
            rule = dict(actionId=key, condition=ALWAYS, targetId=unit[ID])
            choice = skill_choice(battle, actor, rule)
            if choice:
                choices.append(choice)

    return preferred_recovery(
        choices,
        restored=lambda skill, target: effective_healing(actor, skill, target),
        order=battle_priorities.recovery,
    )


def can_use_skill(actor: dict, key: str, action: dict, budget: int) -> bool:
    """사거리 판정 전에 실행 또는 예측 시점의 AP와 저장된 사용 조건을 검사한다."""
    return budget >= action[AP_COST] and meets_skill_requirements(actor, key, action)


def meets_skill_requirements(actor: dict, key: str, action: dict) -> bool:
    """이동이나 AP 회복만으로 충족할 수 없는 사용자·신체·장비 조건을 확인한다."""
    if key == GUILD_THRUST and not guild_spear(actor):
        return False
    if action.get(REQUIRES_FEEDING_ANATOMY):
        # 구 아군 사본은 생성 시 적합한 동작만 저장하고 신체 조건 자체는 저장하지 않았다.
        if actor.get(FEEDING_ANATOMY, actor.get(SIDE) == ALLY) is not True:
            return False
    required = action.get(REQUIRED_EQUIPMENT)
    if not required:
        return True
    weapon = actor.get(EQUIPMENT, {}).get(SLOTS, {}).get(MAIN_HAND)
    return bool(weapon and weapon.get(CATEGORY) == required and weapon.get(DURABILITY, 0) > 0)


def skill_choice(battle, actor, rule):
    key = rule.get(ACTION_ID)
    action = actor.get(SKILL_ACTIONS, {}).get(key)
    if not action or not can_use_skill(actor, key, action, actor[AP]):
        return None
    effect = action[EFFECT]
    healing = effect == HEALING
    friendly = healing or effect in (PROTECT, RALLY, SWAP)
    if effect == SWAP and battle.get("swapTurn") == battle["turnId"]:
        return None
    options = []
    for target in battle[UNITS]:
        if TARGET_ID in rule and target[ID] != rule[TARGET_ID]:
            continue
        if not target[HP] or (target[SIDE] == actor[SIDE]) != friendly:
            continue
        steps = grid_distance(actor[POSITION], target[POSITION])
        if not within_range(steps, *skill_range(action)):
            continue
        if effect in (PROTECT, SWAP) and not adjacent(battle, actor, target):
            continue
        if effect == PROTECT and any(
            u.get(PROTECTING_ID) or u.get(PROTECTED_BY_ID) for u in (actor, target)
        ):
            continue
        if effect == RALLY and target.get("guard"):
            continue
        if friendly:
            fraction = health_ratio(target)
            if (healing and fraction >= 1) or (
                rule[CONDITION] == ALLY_HP and fraction > health_threshold(rule)
            ):
                continue
            if healing and rule[CONDITION] == SELF_HP and target is not actor:
                continue
        options.append(SkillTarget(target, steps, priority=fraction if friendly else 0))
    selected = preferred_skill_target(options, order=battle_priorities.skill_target)
    if selected is not None:
        return rule[ACTION_ID], action, selected


def push_destination(battle, actor, target, intended):
    """의도한 상대의 방향으로 실제 피격자를 밀며 체급 차이로 거리를 정한다."""
    board = battle[BATTLEFIELD]
    origin = target[POSITION]
    if target.get(story_duel.WARD):
        return origin
    direction = cardinal_step(actor[POSITION], intended[POSITION])
    if direction is None:
        return origin
    blocked = occupied(battle, target)
    steps = 3 + size_rank(actor) - size_rank(target)

    return advance_unit(board, target, direction, steps, blocked)


def recover_ap(unit, battle=None):
    """최대 행동력이 있는 유닛에만 다음 턴 페널티를 한 번 적용한다."""
    if MAX_AP not in unit:
        return
    unit[AP] = next_turn_ap(unit, battle)
    unit.pop(RECOVERY_PENALTY, None)


def skill_damage(actor: dict, action: dict, target: dict, multiplier: int, *, intended: dict | None = None) -> int:
    """창의 거리는 원래 대상 기준이다. 방어력과 방어 태세는 실제 피격자에게서 읽는다."""
    scale = action[POWER]
    if (guild_spear(actor) and action == actor[SKILL_ACTIONS][GUILD_THRUST]
            and distance(point(actor[POSITION]), point((intended or target)[POSITION])) == 1):
        scale = action[ADJACENT_POWER]
    if action[EFFECT] == MAGIC_DAMAGE:
        power = 1000 + 2 * actor[SPIRIT]
    else:
        power = actor[ATTACK_VALUE] * ATTRIBUTE_POINT_FRACTION_SCALE
    return hit_damage(
        power, target[DEFENSE_VALUE], target.get(GUARDING, False),
        attack_units_per_point=ATTRIBUTE_POINT_FRACTION_SCALE, attack_basis_points=scale,
        defense_multiplier=multiplier, defense_basis_points=defense_rate(action),
    )


def execute_skill(battle, actor, action, target, action_id, *, hit=None):
    actor[AP] -= action[AP_COST]
    if action[EFFECT] == PROTECT:
        actor[PROTECTING_ID] = target[ID]
        target[PROTECTED_BY_ID] = actor[ID]
        return
    if action[EFFECT] == SWAP:
        actor["position"], target["position"] = target["position"], actor["position"]
        battle["swapTurn"] = battle["turnId"]
        release_broken_links(battle)
        return
    if action[EFFECT] == RALLY:
        target["guard"] = True
        return
    if action[EFFECT] == HEALING:
        heal(target, healing_power(actor, action))
        return
    intended = target
    target, multiplier = hit_target(battle, intended)
    maximum = skill_damage(actor, action, target, multiplier, intended=intended)
    damage = roll_attack_damage(battle, maximum)
    if hit is not None:
        hit["damage"] = damage
    loss = damage_loss(exact_hp(target), damage)
    heal(target, -loss)
    story_duel.release_ward(battle, target)
    if action[DRAIN]:
        heal(actor, scale_amount(loss, action[DRAIN]))
    if action_id == HARASSING_CUT and loss and target["hp"] and "maxAp" in target:
        target[RECOVERY_PENALTY] = 2
    if action_id == PUSH_KICK and (target is intended or target["hp"]):
        target["position"] = push_destination(battle, actor, target, intended)
    release_broken_links(battle)
    return target
