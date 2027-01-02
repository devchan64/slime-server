"""플레이어와 대여 동료의 전투 시작 AP와 장착 스킬을 고정한다."""
from app.domain import support_magic, battle_learning
from app.domain import common_actions as common
from app.domain import game_states, swordplay as sword
from app.longsword_identifiers import BATTLE_ACTION_LOADOUT, BATTLE_SKILL_LOADOUT
from slime_engine.facing import movement_facings
from slime_engine.battle_actions import clear_line, reacts_to_attack, reacts_to_entry
from slime_engine.battlefield import permits_battle_step

from app.combat_stats import CATEGORY, DURABILITY, PHYSICAL_ACTIVITY, SKILLS, SLOTS, player_stats, LOADOUT, LONGSWORD_TECHNIQUE
from app.domain import battle_priorities, skill_loadout
from app.domain.equipment_slots import ACCESSORY_SLOTS, REQUIRED_TOOL, TOOL
from app.domain.battle_skills import (
    ACTIONS, CONFIRMED_SKILL, DAMAGE_EFFECTS, DEFENSE_RATE as DEFENSE_RATE, EFFECT, MAGIC_DAMAGE, defense_rate,
    PHYSICAL_DAMAGE, PHYSICAL_DRAIN as PHYSICAL_DRAIN, REQUIRES_FEEDING_ANATOMY, SKILL_ID,
)
from slime_engine.health import HP_SCALE
from app.domain.battle_stats import (
    BODY, EQUIPMENT, MAIN_HAND, REQUIRED_EQUIPMENT, BASIC_ATTACK_AVAILABLE, LONGSWORD,
    ATTACK_VALUE, DEFENSE_VALUE, SPIRIT, hit_damage,
    DRAIN, HEALING, HP, POWER, effective_healing, health_ratio, exact_hp as exact_hp, heal as heal, healing_power,
)
from slime_engine.health import damage_loss
from slime_engine import battle_actions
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

from app.battle_damage import DAMAGE_RANDOM, physical_damage, roll_attack_damage
from app.postgres_game_inventory import DEFINITION_ID, DEFINITION_VERSION, INSTANCE_ID, WEIGHT_GRAMS, catalog
from app.domain.battle_footprint import ID, UNITS, size_rank, battle_unit_cells
from app.postgres_game_movement import ALLY, BATTLEFIELD, POSITION, occupied
from slime_engine.geometry import BLOCKED, cardinal_step, distance, grid_distance, point, within_range
from slime_engine.targeting import (
    ATTACK_RANGE, MAXIMUM_RANGE, PROTECTED_BY_ID, PROTECTING_ID, RecoveryChoice, SkillTarget, preferred_recovery, preferred_skill_target, skill_range,
)
from slime_engine.battle_routes import MOVED_STEPS, advance_unit
from app.domain import story_regions, world_drops, world_mutations
from app.domain.action_points import (
    basic_attack_cost,
    ACTION_POINTS, AP, AP_COST, AP_PER_ATTRIBUTE_POINT, GRAMS_PER_AP, MAX_AP, MINIMUM_EFFECTIVE_AP,
    RECOVERY_PENALTY, next_turn_ap as next_turn_ap,
)
from app.domain.player_precision import (
    ATTRIBUTES, ATTRIBUTE_POINT_FRACTION_SCALE, SPIRIT_ATTRIBUTE, read_attribute_hundredths,
)


KNOCKOUT_VALUE = 5
GUARD_VALUE = 3
SPLIT_DAMAGE_COST = 4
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


SKILL_ACTIONS = sword.ACTIONS_FIELD
FEEDING_ANATOMY = skill_loadout.FEEDING_ANATOMY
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


def attack_weight_limit(base_units: int, cost: int, weight: int, grams_per_ap: int) -> dict:
    """기본 AP가 모자라면 감량으로 도달 가능한 중량 상한이 없다."""
    remaining = base_units - cost * ATTRIBUTE_POINT_FRACTION_SCALE
    if remaining < 0:
        return dict(cost=cost, missingBaseHundredths=-remaining)
    limit = (remaining // ATTRIBUTE_POINT_FRACTION_SCALE + 1) * grams_per_ap - 1
    return dict(cost=cost, missingBaseHundredths=0, maximumWeightG=limit, reduceWeightG=max(0, weight - limit))


def equipment_ap_summary(data: dict, slots: dict, rules: dict) -> dict:
    """전투와 장착 미리보기에서 동일한 중량 감점과 최소 AP를 적용한다."""
    spirit = _spirit_hundredths(data)
    skills = data.get(SKILLS, {})
    ap_rules = rules[ACTION_POINTS]
    weight = _equipped_weight_grams(slots, rules)
    attributes = read_attribute_hundredths(data, BODY) + spirit
    base_ap = 1 + skills.get(PHYSICAL_ACTIVITY, 0)
    gain = ap_rules.get(AP_PER_ATTRIBUTE_POINT, 1)
    parameters = dict(
        attribute_units=attributes,
        base_ap=base_ap,
        units_per_point=ATTRIBUTE_POINT_FRACTION_SCALE,
        grams_per_ap=ap_rules[GRAMS_PER_AP],
        gain_per_point=gain,
    )
    base = maximum_ap(weight_grams=0, **parameters)
    minimum = ap_rules.get(MINIMUM_EFFECTIVE_AP, 0)
    effective = maximum_ap(weight_grams=weight, minimum_ap=minimum, **parameters)
    grams = ap_rules[GRAMS_PER_AP]
    penalty = weight // grams
    summary = dict(policyVersion=1, totalWeightG=weight, baseMaxAp=base, penaltyAp=penalty,
                   effectiveMaxAp=effective, minimumEffectiveAp=minimum)
    if story_regions.is_world_player(data):
        scale = ATTRIBUTE_POINT_FRACTION_SCALE
        base_units = base_ap * scale + attributes * gain
        summary.update(worldAttackBudget=dict(
            baseHundredths=base_units, effectiveHundredths=max(minimum * scale, base_units - penalty * scale),
            gramsPerAp=grams,
            basic=attack_weight_limit(base_units, basic_attack_cost(ap_rules), weight, grams),
            preserve=attack_weight_limit(base_units, world_drops.PRESERVE_COST, weight, grams),
        ))
    return summary


def available_battle_actions(data: dict) -> dict:
    """슬롯 선택과 전투 시작에 같은 습득·해부 조건을 적용한다. 무기 장착은 전투에서 판정한다."""
    return skill_loadout.unlocked_actions(
        catalog()[ACTIONS], data.get(SKILLS, {}), feeding_anatomy=data.get(FEEDING_ANATOMY) is True,
        learned=skill_loadout.learned_actions(data),
    )


def inherited_slots(data: dict, available: dict) -> list[str] | None:
    """이관 당시 스킬 편성은 당시 보유분만 포함한다. 새 전수는 명시 편성으로만 추가한다."""
    if BATTLE_ACTION_LOADOUT in data:
        return None
    receipts = skill_loadout.learned_actions(data)
    if receipts is None:
        return None
    return [
        key for skill in data.get(BATTLE_SKILL_LOADOUT, [])
        for key, action in available.items()
        if key != sword.BODY_GUARD and action[skill_loadout.SKILL_ID] == skill
        and receipts[key][skill_loadout.SOURCE_KIND] == skill_loadout.ActionSource.LEGACY
    ]


def capture_tactics(unit: dict, data: dict) -> None:
    """전투 시작 시점의 AP와 스킬을 유닛에 고정한다. 영성이 없는 기록은 1점으로 본다."""
    rules = catalog()
    spirit = _spirit_hundredths(data)
    skills = data.get(SKILLS, {})
    maximum = equipment_ap_summary(data, unit[EQUIPMENT][SLOTS], rules)[EFFECTIVE_MAX_AP]
    available = available_battle_actions(data)
    selected = data.get(BATTLE_ACTION_LOADOUT)
    if selected is None:
        selected = inherited_slots(data, available)
    loadout = None
    if selected is not None:
        loadout = skill_loadout.ActionLoadout(tuple(sword.current_slots(selected)))
    actions = skill_loadout.battle_action_snapshot(
        available, skills, loadout, data.get(BATTLE_SKILL_LOADOUT, [])
    )
    if loadout is not None:
        unit[BATTLE_ACTION_LOADOUT] = list(loadout.action_ids)
    if FEEDING_ANATOMY in data:
        unit[FEEDING_ANATOMY] = data[FEEDING_ANATOMY]
    unit[sword.POLICY] = 1
    weapon = unit[EQUIPMENT][SLOTS].get(MAIN_HAND)
    # 오픈월드의 일반 공격과 보존 타격은 검술 슬롯과 독립적으로 열린다.
    if story_regions.is_world_player(data):
        broken_sword = weapon and weapon.get(CATEGORY) == LONGSWORD and not sword.armed(unit)
        unit[BASIC_ATTACK_AVAILABLE] = skills.get(PHYSICAL_ACTIVITY, 0) >= 1 and not broken_sword
    elif weapon and weapon.get(CATEGORY) == LONGSWORD:
        unit[BASIC_ATTACK_AVAILABLE] = False
    if sword.armed(unit) and ATTRIBUTES in data:
        # 검술 성장분은 동작 위력에만 더한다.
        base_skills = {**skills, LONGSWORD_TECHNIQUE: 0}
        unit[sword.SWORD_ATTACK] = player_stats({**data, SKILLS: base_skills, LOADOUT: unit[EQUIPMENT]})[0]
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


def skill_blocker(actor: dict, key: str, action: dict, budget: int, *, has_target=True):
    """대상 탐색 전에는 사용자 조건만, 탐색 후에는 대상 유무까지 같은 순서로 판정한다."""
    recovery = actor.get(sword.PARRY_RECOVERY, 0) if key in sword.COUNTERS else 0
    return battle_actions.action_blocker(
        budget, action[AP_COST], recovery=recovery, has_target=has_target,
        eligible=meets_skill_requirements(actor, key, action),
    )


def can_use_skill(actor: dict, key: str, action: dict, budget: int) -> bool:
    return skill_blocker(actor, key, action, budget) is None


def meets_skill_requirements(actor: dict, key: str, action: dict) -> bool:
    """이동이나 AP 회복만으로 충족할 수 없는 사용자·신체·장비 조건을 확인한다."""
    if key == sword.SWORD_GUARD and not sword.armed(actor):
        return False
    if key in common.SELF_ACTIONS and key in actor.get(common.USED, ()):
        return False
    if key == GUILD_THRUST and not guild_spear(actor):
        return False
    if action.get(REQUIRES_FEEDING_ANATOMY):
        # 구 아군 사본은 생성 시 적합한 동작만 저장하고 신체 조건 자체는 저장하지 않았다.
        if actor.get(FEEDING_ANATOMY, actor.get(SIDE) == ALLY) is not True:
            return False
    slots = actor.get(EQUIPMENT, {}).get(SLOTS, {})
    if REQUIRED_TOOL in action and not any(
        tool and tool.get(CATEGORY) == TOOL and tool.get(DEFINITION_ID) == action[REQUIRED_TOOL]
        and tool.get(DURABILITY, 0) > 0
        for tool in (slots.get(slot) for slot in ACCESSORY_SLOTS)
    ):
        return False
    required = action.get(REQUIRED_EQUIPMENT)
    if not required:
        return True
    weapon = slots.get(MAIN_HAND)
    return bool(weapon and weapon.get(CATEGORY) == required and weapon.get(DURABILITY, 0) > 0)


def open_cells(battle, actor):
    board = battle[BATTLEFIELD]
    blocked = occupied(battle, actor)
    return [cell for cell in sword.neighboring_cells(actor)
            if point(cell) not in blocked and permits_battle_step(board, actor[POSITION], cell)]


def automatic_watch_cell(battle, actor):
    enemies = [unit for unit in battle[UNITS] if unit[HP] and unit[SIDE] != actor[SIDE]]
    if not enemies:
        return None
    return min(open_cells(battle, actor), default=None,
               key=lambda cell: min(grid_distance(cell, unit[POSITION]) for unit in enemies))


def wind_path(battle, actor, target):
    """선택한 적이 걸친 직선을 찾고, 충돌 전까지의 칸과 적을 가까운 순으로 고정한다."""
    board = battle[BATTLEFIELD]
    blocked = {point(cell) for cell in board[BLOCKED]}
    occupants = {cell: unit for unit in battle[UNITS] if unit[HP] and unit is not actor
                 for cell in battle_unit_cells(unit, unit[POSITION], board)}
    origin = actor[POSITION]
    x, y = point(origin)
    for first in sword.neighboring_cells(actor):
        dx, dy = cardinal_step(origin, first)
        cells, victims = [], []
        previous = origin
        for cell in (first, dict(column=x + 2 * dx, row=y + 2 * dy)):
            if point(cell) in blocked or not permits_battle_step(board, previous, cell):
                break
            unit = occupants.get(point(cell))
            if unit and unit[SIDE] == actor[SIDE]:
                break
            cells.append(cell)
            if unit and unit not in victims:
                victims.append(unit)
            previous = cell
        if target in victims:
            return cells, victims
    return [], []


def wind_strike(action, victims):
    if len(victims) == 2:
        return {**action, POWER: action[sword.SPLIT_POWER]}
    return action


def movement_destination(battle: dict, actor: dict, key: str, target: dict) -> dict | None:
    """미리보기와 실행에서 같은 통행·점유 조건으로 한 걸음을 판정한다."""
    if actor.get(sword.STOPPED):
        return None
    blocked = occupied(battle, actor)
    cells = [cell for cell in open_cells(battle, actor)
             if not blocked.intersection(battle_unit_cells(actor, cell, battle[BATTLEFIELD]))]
    if key == common.CHARGE:
        cell = common.charge_cell(actor, target, cells)
        if cell and permits_battle_step(battle[BATTLEFIELD], cell, target[POSITION]):
            return cell
        return None
    enemies = [u for u in battle[UNITS] if u[HP] and u[SIDE] != actor[SIDE]]
    return common.retreat_cell(actor, enemies, cells)


def legal_sword_target(battle, actor, key, target):
    if key == common.CHARGE:
        return movement_destination(battle, actor, key, target) is not None
    if key == sword.WIND_PATH:
        return bool(wind_path(battle, actor, target)[1])
    if key == sword.THRUST:
        return clear_line(
            actor[POSITION], target[POSITION], skill_range(actor[SKILL_ACTIONS][key])[1],
            occupied=occupied(battle, actor),
            permits_step=lambda start, end: permits_battle_step(battle[BATTLEFIELD], start, end),
        )
    if key == sword.DOUBLE:
        return grid_distance(actor[POSITION], target[POSITION]) == 1 and bool(sword.second_targets(battle, actor, target))
    if key == sword.DISENGAGE:
        return bool(sword.guard_value(target))
    if key == sword.PARRY:
        return sword.armed(target)
    return True


def skill_choice(battle, actor, rule):
    key = rule.get(ACTION_ID)
    action = actor.get(SKILL_ACTIONS, {}).get(key)
    if not action or not can_use_skill(actor, key, action, actor[AP]):
        return None
    if key in common.SELF_ACTIONS:
        if rule.get(TARGET_ID, actor[ID]) != actor[ID]:
            return None
        if key == common.RETREAT and movement_destination(battle, actor, key, actor) is None:
            return None
        return key, action, actor
    if key in sword.GUARDS:
        if sword.preferred_guard(actor) == key and rule.get(TARGET_ID, actor[ID]) == actor[ID]:
            return key, action, actor
        return None
    if key == sword.POINT:
        # 자동 패턴은 가까운 상대가 진입할 수 있는 방향을 택한다.
        if TARGET_ID in rule:
            return None
        cell = automatic_watch_cell(battle, actor)
        return (key, action, actor) if cell else None
    effect = action[EFFECT]
    healing = effect == HEALING
    friendly = healing or effect in (support_magic.BARRIER, PROTECT, RALLY, SWAP)
    if effect == SWAP and battle.get("swapTurn") == battle["turnId"]:
        return None
    options = []
    for target in battle[UNITS]:
        if TARGET_ID in rule and target[ID] != rule[TARGET_ID]:
            continue
        if not target[HP] or (target[SIDE] == actor[SIDE]) != friendly:
            continue
        steps = grid_distance(actor[POSITION], target[POSITION])
        if key != sword.WIND_PATH and not within_range(steps, *skill_range(action)):
            continue
        if not legal_sword_target(battle, actor, key, target):
            continue
        if effect in (PROTECT, SWAP) and not adjacent(battle, actor, target):
            continue
        if effect == PROTECT and any(
            u.get(PROTECTING_ID) or u.get(PROTECTED_BY_ID) for u in (actor, target)
        ):
            continue
        if effect in support_magic.EFFECTS and effect in target:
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
    steps = world_mutations.push_steps(target, 3 + size_rank(actor) - size_rank(target))

    return advance_unit(board, target, direction, steps, blocked)


def recover_ap(unit, battle=None):
    """최대 행동력이 있는 유닛에만 다음 턴 페널티를 한 번 적용한다."""
    unit.pop(MOVED_STEPS, None)
    sword.expire(unit)
    unit.pop(common.CROUCHING, None)
    if MAX_AP not in unit:
        return
    unit[AP] = next_turn_ap(unit, battle)
    unit.pop(RECOVERY_PENALTY, None)


def skill_damage(actor: dict, action: dict, target: dict, multiplier: int, *, intended: dict | None = None, counter=False) -> int:
    """창의 거리는 원래 대상 기준이다. 방어력과 방어 태세는 실제 피격자에게서 읽는다."""
    scale = action[POWER]
    if (guild_spear(actor) and action == actor[SKILL_ACTIONS][GUILD_THRUST]
            and distance(point(actor[POSITION]), point((intended or target)[POSITION])) == 1):
        scale = action[ADJACENT_POWER]
    if action[EFFECT] == MAGIC_DAMAGE:
        power = 1000 + 2 * actor[SPIRIT]
    else:
        attack = actor[ATTACK_VALUE]
        if action.get(SKILL_ID) == LONGSWORD_TECHNIQUE:
            attack = actor.get(sword.SWORD_ATTACK, attack)
        if common.MINIMUM_ATTACK_BONUS in action:
            # 방어·엄호·웅크리기 전에 공격력만 보정한다. 피해 자체에는 하한을 추가하지 않는다.
            attack = max(scale_amount(attack, scale), attack + action[common.MINIMUM_ATTACK_BONUS])
            scale = BASIS_POINTS
        power = attack * ATTRIBUTE_POINT_FRACTION_SCALE
    bypass = action.get(sword.BYPASS_GUARD, False) and (intended is None or intended is target)
    guard = False if bypass else sword.guard_value(target)
    return hit_damage(
        power, target[DEFENSE_VALUE], sword.RETURN_REDUCTION if counter else guard,
        attack_units_per_point=ATTRIBUTE_POINT_FRACTION_SCALE, attack_basis_points=scale,
        defense_multiplier=multiplier, defense_basis_points=defense_rate(action),
    )


def attack_value(battle: dict, recipient: dict, maximum: int) -> Fraction:
    """균등 피해에서 남은 HP까지만 세고 처치 확률에 상대 행동 한 번의 가치를 더한다."""
    return battle_actions.hit_value(recipient[HP], maximum, DAMAGE_RANDOM in battle,
                                    knockout_value=KNOCKOUT_VALUE)


def best_secondary(battle: dict, actor: dict, first: dict) -> tuple[dict, Fraction]:
    """직각 후보가 있는 자동 공격에서 실제 피격자별 방어와 잔여 HP를 비교한다."""
    skill = actor[SKILL_ACTIONS][sword.DOUBLE]

    def evaluate(unit):
        recipient, factor = hit_target(battle, unit)
        maximum = skill_damage(actor, skill, recipient, factor, intended=unit)
        return unit, attack_value(battle, recipient, maximum)

    candidates = sword.second_targets(battle, actor, first)
    return max(map(evaluate, candidates), key=lambda pair: pair[1])


def multi_attack_value(battle: dict, actor: dict, target: dict, key: str, maximum: int, cost: int) -> Fraction:
    """복수 공격이 가능한 상황에서 후속 베기와 방어를 남길 수 있는지 비교한다."""
    recipient, factor = hit_target(battle, target)
    primary = attack_value(battle, recipient, maximum)
    extra = follow_up_value = Fraction()
    split_penalty = guard_penalty = 0
    if key == sword.DOUBLE:
        secondary, extra = best_secondary(battle, actor, target)
        other, multiplier = hit_target(battle, secondary)
        second_maximum = skill_damage(actor, actor[SKILL_ACTIONS][key], other, multiplier, intended=secondary)
        # 둘 모두 확실히 살아남으면 다음 턴에도 두 번 공격받을 수 있다.
        if maximum < recipient[HP] and second_maximum < other[HP]:
            split_penalty = SPLIT_DAMAGE_COST
    remaining = actor[AP] - cost
    skills = actor[SKILL_ACTIONS]
    guard = sword.preferred_guard(actor)
    reserve = skills[guard][AP_COST] if guard else 0
    cut = skills.get(sword.CUT)
    if remaining < reserve:
        guard_penalty = GUARD_VALUE
    elif cut and remaining >= reserve + cut[AP_COST]:
        follow_up = skill_damage(actor, cut, recipient, factor, intended=target)
        follow_up_value = attack_value(battle, recipient, follow_up)
    return battle_actions.attack_value(
        primary, primary_hp=recipient[HP], secondary=extra, split_penalty=split_penalty,
        guard_penalty=guard_penalty, follow_up=follow_up_value,
    )


def execute_skill(battle, actor, action, target, action_id, *, hit=None, secondary=None, cell=None):
    if action_id == sword.SWORD_GUARD and not sword.armed(actor):
        raise ValueError("롱소드 방어에는 사용 가능한 롱소드가 필요합니다.")
    destination = None
    if action[EFFECT] in support_magic.EFFECTS or action_id in (*common.SELF_ACTIONS, common.CHARGE, common.BODY_CHECK):
        if not actor[HP] or not target[HP] or not skill_choice(
                battle, actor, dict(actionId=action_id, targetId=target[ID], condition=ALWAYS)):
            raise ValueError("사용할 수 없는 공통 액션입니다.")
        if action_id in (common.CHARGE, common.RETREAT):
            destination = movement_destination(battle, actor, action_id, target)
    additional = ()
    if action_id == sword.WIND_PATH:
        _, victims = wind_path(battle, actor, target)
        if not victims:
            raise ValueError('바람길이 닿는 적이 없습니다.')
        action = wind_strike(action, victims)
        target, *additional = victims
        if hit is not None:
            hit.update(intended=target)
    actor[AP] = battle_actions.spend_ap(actor[AP], action[AP_COST])
    if action_id in common.SELF_ACTIONS:
        actor.setdefault(common.USED, []).append(action_id)
    if action_id == common.CROUCH:
        actor[common.CROUCHING] = action[POWER]
        return
    if destination is not None:
        origin = actor[POSITION]
        facings = movement_facings(origin, [destination])
        actor.update(position=destination, facing=facings[-1])
        if hit is not None:
            hit.update(movement=dict(origin=origin, path=[destination], pathFacings=facings,
                                     position=destination, facing=facings[-1], movementStopped=False))
        release_broken_links(battle)
        interrupted = interrupt_step(battle, actor)
        if interrupted or not actor[HP] or action_id == common.RETREAT:
            return
    if action_id in sword.GUARDS:
        sword.activate_guard(actor, action_id)
        return
    if action_id in sword.COUNTERS:
        battle_actions.reserve_reaction(
            actor, sword.PARRY_TARGET, target[ID], recovery_field=sword.PARRY_RECOVERY,
            rest_turns=1 if action.get(sword.REST_AFTER_PARRY) else 0,
        )
        return
    if action_id == sword.POINT:
        battle_actions.reserve_reaction(actor, sword.WATCH_CELL, cell or automatic_watch_cell(battle, actor))
        return
    if action[EFFECT] in support_magic.EFFECTS:
        support_magic.cast(actor, target, action[EFFECT], action[POWER])
        return
    if action[EFFECT] == PROTECT:
        actor[PROTECTING_ID] = target[ID]
        target[PROTECTED_BY_ID] = actor[ID]
        return
    if action[EFFECT] == SWAP:
        cancel_displaced(battle, actor)
        cancel_displaced(battle, target)
        actor["position"], target["position"] = target["position"], actor["position"]
        battle["swapTurn"] = battle["turnId"]
        release_broken_links(battle)
        return
    if action[EFFECT] == RALLY:
        target["guard"] = True
        return
    if action[EFFECT] == HEALING:
        before = exact_hp(target)
        heal(target, healing_power(actor, action))
        if hit is not None:
            hit[HEALING] = (exact_hp(target) - before) / HP_SCALE
        return
    if action.get(SKILL_ID) == LONGSWORD_TECHNIQUE and parried(battle, actor, target):
        if hit is not None:
            hit.update(damage=0)
        return target
    if action_id == sword.DOUBLE:
        additional = (secondary or best_secondary(battle, actor, target)[0],)

    direct = direct_melee_attack(actor, action, action_id)
    counter = take_return_wind(battle, actor, target, direct)

    def strike(intended, followup):
        details = {} if followup else hit
        actual = deal_skill_hit(battle, actor, action, intended, action_id, details, counter=counter and not followup)
        if followup:
            queue_hit(battle, actor, actual, action_id, dict(details, intended=intended))
        return actual

    return battle_actions.resolve_hits(target, additional, alive=lambda unit: unit[HP] > 0, hit=strike)


def deal_skill_hit(battle, actor, action, intended, action_id, hit, *, counter=False):
    target, multiplier = hit_target(battle, intended)
    counter = counter and target is intended
    maximum = skill_damage(actor, action, target, multiplier, intended=intended, counter=counter)
    melee = direct_melee_attack(actor, action, action_id)
    if melee:
        maximum = common.melee_limit(target, maximum, sword.guard_value(target), counter=counter)
    reduced = False
    if battle_learning.REVIEWS in battle and not counter and sword.guard_value(target):
        unguarded = skill_damage(actor, action, target | {sword.GUARDING: False}, multiplier,
                                 intended=None if intended is target else intended)
        if melee:
            unguarded = common.melee_limit(target, unguarded, False)
        reduced = maximum < unguarded
    if action[EFFECT] == MAGIC_DAMAGE:
        damage = roll_attack_damage(battle, maximum)
    else:
        damage = physical_damage(battle, actor, target, maximum, roll_attack_damage, melee=melee)
    damage = world_mutations.direct_damage(target, damage)
    damage = support_magic.reduced_damage(actor, target, damage, consume=True)
    if hit is not None:
        hit["damage"] = damage
    loss = damage_loss(exact_hp(target), damage)
    heal(target, -loss)
    if battle_learning.REVIEWS in battle and loss:
        battle_learning.record_hit(battle, actor, target, basic=False, melee=melee, reduced=reduced, action_id=action_id)
    story_duel.release_ward(battle, target)
    if action[DRAIN]:
        heal(actor, scale_amount(loss, action[DRAIN]))
    if action_id == HARASSING_CUT and loss and target["hp"] and "maxAp" in target:
        target[RECOVERY_PENALTY] = 2
    if action_id == PUSH_KICK and damage and (target is intended or target["hp"]):
        destination = push_destination(battle, actor, target, intended)
        if destination != target[POSITION]:
            cancel_displaced(battle, target)
            target[POSITION] = destination
    release_broken_links(battle)
    if counter and damage:
        finish_return_wind(battle, target, actor)
    return target


def queue_hit(battle, source, target, key, hit):
    """동일 명령의 후속 타격을 원 행동 다음에 기록한다. AP나 행동 종료 효과는 중복 적용하지 않는다."""
    units = battle[UNITS]
    battle.setdefault(sword.EXTRA_HITS, []).append((units.index(source), units.index(target), key, hit))


def release_parries(battle, actor):
    for defender in battle[UNITS]:
        if defender.get(sword.PARRY_TARGET) == actor[ID]:
            defender.pop(sword.PARRY_TARGET)


def cancel_displaced(battle, actor):
    actor.pop(sword.PARRY_TARGET, None)
    actor.pop(sword.WATCH_CELL, None)
    release_parries(battle, actor)


def react(battle, defender, attacker, key):
    hit = {}
    victim = deal_skill_hit(battle, defender, defender[SKILL_ACTIONS][key], attacker, key, hit)
    queue_hit(battle, defender, victim, key, hit)


def direct_melee_attack(source, action=None, action_id=None):
    """기본 공격과 기술의 단일 근접 타격 여부를 자동 선택과 실제 피격에 공통 적용한다."""
    if action is None:
        return (source.get(story_duel.MOTION, story_duel.MELEE) == story_duel.MELEE
                and source.get(ATTACK_RANGE, (1, 1))[1] == 1 and not source.get(story_duel.TELEGRAPH))
    return (action[EFFECT] in (PHYSICAL_DAMAGE, PHYSICAL_DRAIN)
            and action_id not in (sword.WIND_PATH, sword.DOUBLE)
            and (action.get(MAXIMUM_RANGE) == 1 or action_id in (GUILD_THRUST, common.CHARGE)))


def take_return_wind(battle, actor, target, direct):
    """지정 상대의 첫 공격으로 예약을 소모한다. 다른 대상·주문·범위 공격에는 발동하지 않는다."""
    ready = False
    for defender in battle[UNITS]:
        if (sword.RETURN_WIND not in defender.get(SKILL_ACTIONS, {})
                or defender.get(sword.PARRY_TARGET) != actor[ID]):
            continue
        defender.pop(sword.PARRY_TARGET)
        if defender is target and direct and sword.armed(defender):
            ready = grid_distance(defender[POSITION], actor[POSITION]) == 1
    return ready


def finish_return_wind(battle, defender, attacker):
    """피해와 밀치기 정산 후 살아서 맞닿은 두 유닛만 반격한다. 반격은 예약을 재발동하지 않는다."""
    if (defender[HP] and attacker[HP] and sword.armed(defender)
            and grid_distance(defender[POSITION], attacker[POSITION]) == 1):
        react(battle, defender, attacker, sword.RETURN_WIND)


def parried(battle, actor, target):
    reserved = reacts_to_attack(target.get(sword.PARRY_TARGET), actor[ID], target[POSITION], actor[POSITION])
    for defender in battle[UNITS]:
        if defender.get(sword.PARRY_TARGET) == actor[ID] and sword.RETURN_WIND not in defender.get(SKILL_ACTIONS, {}):
            defender.pop(sword.PARRY_TARGET)
    if reserved and sword.PARRY in target.get(SKILL_ACTIONS, {}) and sword.armed(target):
        react(battle, target, actor, sword.PARRY)
        return True
    return False


def interrupt_step(battle, actor):
    """자발적인 한 걸음이 끝난 직후에만 검사한다. 진입 비용은 이미 낸 상태다."""
    release_parries(battle, actor)
    for defender in battle[UNITS]:
        if (defender[HP] and reacts_to_entry(defender.get(sword.WATCH_CELL), actor[POSITION],
                                             hostile=defender[SIDE] != actor[SIDE])
                and sword.armed(defender)):
            defender.pop(sword.WATCH_CELL)
            react(battle, defender, actor, sword.POINT)
            actor[sword.STOPPED] = True
            return True
    return False
