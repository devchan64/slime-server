"""플레이어와 대여 동료의 전투 시작 AP와 장착 스킬을 고정한다."""

from fractions import Fraction
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.battle_damage import roll_attack_damage
from app.postgres_game_inventory import catalog
from app.postgres_game_movement import size_rank, footprint, can_step, occupied
from app.postgres_game_world import distance, point
from slime_core.combat import resolve_hit_damage
from slime_core.player_precision import read_attribute_hundredths


AUTOMATIC_PATTERN_RULE_LIMIT = 10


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
        if (self.condition == 'ALWAYS') != (self.hpPercent is None):
            raise ValueError('HP 조건에만 1~100의 비율이 필요합니다.')
        if (self.action == 'SKILL') != (self.actionId is not None):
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
        if self.rules[-1].condition != 'ALWAYS' or self.rules[-1].action != 'END_TURN':
            raise ValueError('마지막 규칙은 항상 턴 종료여야 합니다.')
        return self


GUILD_THRUST = "spear_thrust"


def equip_guild_novice(unit):
    """길드에서 빌린 초보자 전용이다. 플레이어의 습득 목록에는 넣지 않는다."""
    action = dict(name="창 찌르기", skillId="spearmanship", requiredLevel=1, apCost=3,
                  effect="physical_damage", minimumRange=1, maximumRange=2,
                  powerBasisPoints=10000, adjacentPowerBasisPoints=5000,
                  defenseBasisPoints=10000, drainBasisPoints=0, status="confirmed",
                  requiredEquipment=None, requiresFeedingAnatomy=False)
    unit.update(basicAttackAvailable=False, range=[1, 2], battleSkillActions={GUILD_THRUST: action})
    unit.pop("automaticPattern", None)


def guild_spear(unit):
    return (unit.get("sourceKind") == "GUILD" and unit.get("side") == "ally"
            and unit["id"].startswith("loan:") and unit.get("owner") == unit["id"]
            and GUILD_THRUST in unit.get("battleSkillActions", {}))


def capture_tactics(unit, data):
    rules = catalog()
    attrs = data["attributes"]
    spirit = read_attribute_hundredths(data, "spirit") if "spirit" in attrs else 100
    skills = data.get("skills", {})
    base = (1 + skills.get("physical_activity", 0)) * 100 + read_attribute_hundredths(data, "body") + spirit
    weights = {}
    for slot, entry in unit["equipment"]["slots"].items():
        if entry:
            weight = entry.get("weightG")
            if weight is None:
                weight = rules["legacyWeights"].get(
                    (entry.get("definitionId"), entry.get("definitionVersion")), 0
                )
            weights[entry.get("instanceId", slot)] = weight
    penalty = sum(weights.values()) // rules["actionPoints"]["weightGramsPerAp"]
    maximum = max(0, base // 100 - penalty)
    loadout = data.get("battleSkillLoadout", [])
    actions = {
        key: action
        for key, action in rules["actions"].items()
        if action["status"] == "confirmed"
        and action["skillId"] in loadout
        and skills.get(action["skillId"], 0) >= action["requiredLevel"]
        and action["effect"]
        in (
            "physical_damage",
            "magic_damage",
            "healing",
            "physical_drain",
            "protect",
            "rally_guard",
            "swap_positions",
        )
        and (not action["requiresFeedingAnatomy"] or data.get("feedingAnatomy") is True)
    }
    unit.update(ap=maximum, maxAp=maximum, spiritHundredths=spirit, battleSkillActions=actions)


def exact_hp(unit):
    return max(0, unit["hp"] * 100 - unit.get("hpOffset", 0))


def heal(unit, amount):
    hp = min(unit["maxHp"] * 100, exact_hp(unit) + amount)
    unit.update(hp=(hp + 99) // 100, hpOffset=(-hp) % 100)


def adjacent(battle, actor, target):
    a, b = actor["position"], target["position"]
    heights = battle["battlefield"]["elevations"]
    return (
        distance(point(a), point(b)) == 1
        and abs(heights[a["row"]][a["column"]] - heights[b["row"]][b["column"]]) <= 1
    )


def hit_target(battle, target):
    guard = target.get("protectedById")
    if guard:
        for unit in battle["units"]:
            if (
                unit["id"] == guard
                and unit.get("protectingId") == target["id"]
                and unit["hp"]
                and unit["side"] == target["side"]
                and adjacent(battle, unit, target)
            ):
                return unit, 2
    return target, 1


def skill_choice(battle, actor, rule):
    action = actor.get("battleSkillActions", {}).get(rule.get("actionId"))
    if rule.get("actionId") == GUILD_THRUST and not guild_spear(actor):
        return None
    if not action or actor["ap"] < action["apCost"]:
        return None
    required = action["requiredEquipment"]
    weapon = actor["equipment"]["slots"].get("main_hand")
    if required and (not weapon or weapon["category"] != required or not weapon["currentDurability"]):
        return None
    effect = action["effect"]
    healing = effect == "healing"
    friendly = healing or effect in ("protect", "rally_guard", "swap_positions")
    if effect == "swap_positions" and battle.get("swapTurn") == battle["turnId"]:
        return None
    options = []
    for target in battle["units"]:
        if "targetId" in rule and target["id"] != rule["targetId"]:
            continue
        if not target["hp"] or (target["side"] == actor["side"]) != friendly:
            continue
        steps = distance(point(actor["position"]), point(target["position"]))
        if not action["minimumRange"] <= steps <= action["maximumRange"]:
            continue
        if effect in ("protect", "swap_positions") and not adjacent(battle, actor, target):
            continue
        if effect == "protect" and any(
            u.get("protectingId") or u.get("protectedById") for u in (actor, target)
        ):
            continue
        if effect == "rally_guard" and target.get("guard"):
            continue
        if friendly:
            fraction = Fraction(exact_hp(target), target["maxHp"])
            if (healing and fraction >= 100) or (
                rule["condition"] == "ALLY_HP" and fraction > rule["hpPercent"]
            ):
                continue
            if healing and rule["condition"] == "SELF_HP" and target is not actor:
                continue
        options.append((fraction if friendly else 0, steps, target["id"], target))
    if options:
        return rule["actionId"], action, min(options)[-1]


def push_destination(battle, actor, target, intended):
    board = battle["battlefield"]
    origin = target["position"]
    x, y = point(actor["position"])
    aim_x, aim_y = point(intended["position"])
    dx, dy = aim_x - x, aim_y - y
    if abs(dx) + abs(dy) != 1:
        return origin
    blocked = occupied(battle, target)
    position = origin
    for _ in range(3 + size_rank(actor) - size_rank(target)):
        x, y = point(position)
        nx, ny = x + dx, y + dy
        if not (0 <= nx < board["columns"] and 0 <= ny < board["rows"]):
            break
        step = dict(column=nx, row=ny)
        if footprint(target, step, board) & blocked:
            break
        if not can_step(board,position,step):
            break
        position = step
    return position


def release_broken_links(battle):
    for guard in battle["units"]:
        if not guard.get("protectingId"):
            continue
        ward = next((u for u in battle["units"] if u["id"] == guard["protectingId"]), None)
        if not ward or not guard["hp"] or not ward["hp"] or not adjacent(battle, guard, ward):
            guard.pop("protectingId")
            if ward and ward.get("protectedById") == guard["id"]:
                ward.pop("protectedById")


def recover_ap(unit, battle=None):
    if "maxAp" in unit:
        penalty = unit.pop("nextTurnApRecoveryPenalty", 0)
        if battle and battle.get("apRecoveryPolicyVersion") == 2:
            gain = max(0, unit["maxAp"] // 2 - penalty)
            unit["ap"] = min(unit["maxAp"], unit["ap"] + gain)
        else:
            unit["ap"] = max(0, unit["maxAp"] - penalty)


def skill_damage(actor, action, target, multiplier, *, intended=None):
    scale = action["powerBasisPoints"]
    if (guild_spear(actor) and action == actor["battleSkillActions"][GUILD_THRUST]
            and distance(point(actor["position"]), point((intended or target)["position"])) == 1):
        scale = action["adjacentPowerBasisPoints"]
    power = (
        1000 + 2 * actor["spiritHundredths"] if action["effect"] == "magic_damage" else actor["attack"] * 100
    )
    defense = target["defense"] * multiplier * action.get("defenseBasisPoints", 10000) // 10000
    return resolve_hit_damage(power * scale // 1000000, defense, target.get("guard", False),
                                 minimum_damage=1, guard_divisor=2)


def execute_skill(battle, actor, action, target, action_id, *, hit=None):
    actor["ap"] -= action["apCost"]
    if action["effect"] == "protect":
        actor["protectingId"] = target["id"]
        target["protectedById"] = actor["id"]
        return
    if action["effect"] == "swap_positions":
        actor["position"], target["position"] = target["position"], actor["position"]
        battle["swapTurn"] = battle["turnId"]
        release_broken_links(battle)
        return
    if action["effect"] == "rally_guard":
        target["guard"] = True
        return
    scale = action["powerBasisPoints"]
    if action["effect"] == "healing":
        heal(target, actor["spiritHundredths"] * scale // 10000)
        return
    intended = target
    target, multiplier = hit_target(battle, intended)
    maximum = skill_damage(actor, action, target, multiplier, intended=intended)
    damage = roll_attack_damage(battle, maximum)
    if hit is not None:
        hit["damage"] = damage
    loss = min(exact_hp(target), damage * 100)
    heal(target, -loss)
    if action["drainBasisPoints"]:
        heal(actor, loss * action["drainBasisPoints"] // 10000)
    if action_id == "longsword_harassing_cut" and loss and target["hp"] and "maxAp" in target:
        target["nextTurnApRecoveryPenalty"] = 2
    if action_id == "longsword_push_kick" and (target is intended or target["hp"]):
        target["position"] = push_destination(battle, actor, target, intended)
    release_broken_links(battle)
    return target
