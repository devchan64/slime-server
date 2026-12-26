"""필드 자원 탐색과 개인 정찰 결과. 관측 결과는 요청자 영수증에만 저장한다."""
from app.domain.battle_stats import ATTACK_PERCENT, BODY, SUPPORT_LEVEL, monster_attack, support_percent
from functools import lru_cache
from secrets import randbelow

import yaml

from app import rule_codes, world_commands
from app.content_release import collect
from app.monster_profiles import profiles
from app.postgres_game_inventory import catalog
from app.postgres_game_points import recover
from app.postgres_game_progression import growth_cost
from app.postgres_game_scouting_history import (
    read_scouting_repeat_attempts,
    record_scouting_attempt_result,
)
from slime_engine.geometry import grid_distance, point
from slime_engine.field_encounter import count_band, scouting_chance, scouting_range, within_field_range
from app.domain.battle_footprint import POSITION
from app.domain.field_encounter import FIELD_SLOTS, INSTANCE_ID, STATE, find_monster
from app.domain.field_points import BALANCE
from app.domain.player import DATA, VERSION
from app.combat_stats import SKILLS
from slime_engine.field_spawn import in_safe_zone
from app.domain.vitality import SPAWN
from app.rule_errors import require
from app.domain import game_states
from app.domain.health_precision import read_health_hundredths
from app.domain.rewards import apply_currency_reward


MAXIMUM_RANGE = "maximumRange"
MINIMUM_USE_LEVEL = "minimumUseLevel"
LITERACY = "literacy"
LITERACY_REQUIRED = "literacyRequired"
SCOUTING = "scouting"
RANGES = "ranges"
SUCCESS = "success"
FP_COST = "fpCost"
MAP_NAME = "name"
VALID_SECONDS = "validSeconds"
ENCOUNTER = "encounter"
ENEMY_COUNT = "enemyCount"
COUNT_BAND = "countBand"
COUNT_MINIMUMS = "countBandMinimums"


@lru_cache(maxsize=1)
def rules():
    files = collect()

    def read(name):
        return yaml.safe_load(files["ledger/skills/" + name])["data"]

    risk = read("scouting-risk.yaml")
    skills = catalog()["skillIndex"]["includes"]["skills"]
    initial = {key: int(read(skills[key])["initial"]) for key in risk["skillIds"]}
    return read("exploration.yaml"), read("scouting.yaml"), risk, initial


def safe(field, position):
    return in_safe_zone(position, field[SPAWN])


def skill_location(db, player, fields):
    data = player["data"]
    row = db.execute("""SELECT c.data FROM game.channels c JOIN game.channel_directory d
        ON d.channel_id=c.id AND c.data->>'mapDefinitionId'=d.map_definition_id
        WHERE c.id=%s AND c.data->>'status'='OPEN' FOR UPDATE OF c""", (player["channel"],)).fetchone()
    require(row, rule_codes.CHANNEL_CLOSED, "열린 채널을 선택하세요.")
    world = row["data"]
    field = fields.get(world["mapDefinitionId"])
    require(field and not field.get("town") and data["mode"] == game_states.PLAYER_FIELD and not data.get("fieldRestStartedAt"),
            rule_codes.INVALID_STATE, "도시 밖 필드에서 사용하세요.")
    require(not safe(field, data["position"]), rule_codes.SKILL_SAFE_ZONE, "안전지대 밖에서 사용하세요.")
    return world, field


def observe(db, player, fields, body, now, kind):
    data = player["data"]
    world, field = skill_location(db, player, fields)
    recover(data, now)
    if kind == world_commands.EXPLORE:
        return dict(exploration=explore(data, field, body.position.model_dump(), body.resourceKind, now))
    return dict(scouting=scout(db, player, world, fields, field, body.monsterId, now))


def explore(data, field, pos, kind, now):
    policy = rules()[0]
    require(point(pos) in field["cells"], rule_codes.EXPLORATION_TARGET_BLOCKED, "통행 가능한 셀을 지정하세요.")
    require(not safe(field, pos), rule_codes.SKILL_SAFE_ZONE, "안전지대 밖에서 탐색하세요.")
    spec = policy["rewards"][kind]
    level = data["skills"].get(spec["skillId"], 0)
    require(level >= policy["minimumUseLevel"] and data["skills"].get("literacy", 0) >= policy["literacyRequired"],
            rule_codes.EXPLORATION_SKILL_REQUIRED, "탐색과 문해 레벨을 확인하세요.")
    require(within_field_range(data[POSITION], pos, min(policy[MAXIMUM_RANGE], 1 + level)),
            rule_codes.EXPLORATION_OUT_OF_RANGE, "탐색 가능한 거리를 벗어났습니다.")
    key = f"{field['name']}:{kind}:{pos['column']}:{pos['row']}"
    history = {k: v for k, v in data.get("explorationCooldowns", {}).items() if v > now}
    require(key not in history, rule_codes.EXPLORATION_COOLDOWN, "재탐색 대기시간이 남아 있습니다.")
    require(data["fp"] >= policy["fpCost"], rule_codes.FP_REQUIRED, "탐색에 필요한 FP가 부족합니다.")
    data["fp"] -= policy["fpCost"]
    success = randbelow(100) < min(policy["maximumSuccessPercent"],
                                   policy["baseSuccessPercent"] + (level - 1) * policy["levelSuccessBonus"])
    history[key] = now + policy["successCooldownSeconds" if success else "failureCooldownSeconds"]
    data["explorationCooldowns"] = history
    reward = None
    if success and kind == "mineral":
        stock = data.setdefault("materials", {})
        item = spec["materialId"]
        stock[item] = stock.get(item, 0) + spec["quantity"]
        reward = dict(kind="material", itemId=item, quantity=spec["quantity"])
    elif success:
        data["coins"] = apply_currency_reward(data["coins"], spec["moneyP"])
        reward = dict(kind="money", amountP=spec["moneyP"])
    return dict(mapId=field["name"], position=pos, resourceKind=kind, succeeded=success,
                fpCost=policy["fpCost"], nextAttemptAt=history[key], reward=reward)


def cumulative(level):
    return sum(growth_cost(i) for i in range(level))


def combat_points(data):
    _, _, risk, initial = rules()
    bases = data.get("attributeGrowthBaselines", {})
    steps = sum(data["attributes"][key] - bases.get(key, 1) for key in risk["attributeIds"])
    learned = data.get("skillGrowthBaselines", {})
    return cumulative(steps) + sum(cumulative(data["skills"].get(k, 0) - learned.get(k, initial[k]))
                                   for k in risk["skillIds"])


def enemy_points(encounter):
    _, variants, species = profiles()
    if encounter.get("skillVariantId"):
        return combat_points(variants[encounter["skillVariantId"]])
    unit = species[encounter["speciesId"]]
    multiplier = support_percent(unit[SUPPORT_LEVEL])
    attack = monster_attack(unit[BODY], unit[SUPPORT_LEVEL], unit[ATTACK_PERCENT])
    body = max(1, unit["body"], unit["defense"], -((5 - unit["hp"]) // 5),
               -((10 * multiplier - attack * 100) // (2 * multiplier)))
    return cumulative(body - 1) + cumulative(unit["supportLevel"] - 1)


def participants(db, player, world, fields, field, now):
    data = player["data"]
    yield data
    party = world["parties"].get(data.get("partyId"))
    if party:
        if player["id"] not in party["members"]:
            return
        rows = db.execute("""SELECT data,seen FROM game.players WHERE channel=%s AND id=ANY(%s)
            AND id<>%s AND seen>%s AND data->>'partyId'=%s""",
            (player["channel"], party["members"], player["id"], now-30, data["partyId"])).fetchall()
        for row in rows:
            member = row["data"]
            if (member["mode"] == game_states.PLAYER_FIELD and not safe(field, member["position"])
                    and now - member.get("lastUserActivityAt", row["seen"]) < 300):
                yield member
    elif data.get("borrowedPartyLoanIds"):
        from app.loan_formation import project_formation
        loans, _ = project_formation(db, player, now, fields)
        for loan, health, _ in loans:
            yield dict(loan["snapshot"], **health)


def grade(team, encounter):
    risk = rules()[2]
    allies = sum(combat_points(p) for p in team if read_health_hundredths(p) > 0 and not p.get("healthRecoveryPending"))
    enemies = encounter["enemyCount"] * enemy_points(encounter)
    if not allies:
        return "VERY_HIGH" if enemies else "UNKNOWN"
    for name, bound in zip(("LOW", "EVEN", "HIGH"), risk["gradeBoundaries"], strict=True):
        if enemies * risk["ratioDenominator"] < allies * bound:
            return name
    return "VERY_HIGH"


def scout(db, player, world, fields, field, mid, now):
    """거리와 비용 검사를 마친 뒤 한 번만 추첨한다. 실패해도 시도 이력과 FP 차감이 남는다."""
    data = player[DATA]
    _, policy, risk, _ = rules()
    monster = find_monster(world, mid)
    require(monster and monster[STATE] == game_states.MONSTER_AVAILABLE and mid in field[FIELD_SLOTS],
            rule_codes.SCOUTING_TARGET_UNAVAILABLE, "정찰할 수 없는 대상입니다.")
    level = data[SKILLS].get(SCOUTING, 0)
    require(level >= policy[MINIMUM_USE_LEVEL] and data[SKILLS].get(LITERACY, 0) >= policy[LITERACY_REQUIRED],
            rule_codes.SCOUTING_SKILL_REQUIRED, "정찰과 문해 레벨을 확인하세요.")
    tiles = grid_distance(data[POSITION], monster[POSITION])
    require(tiles <= scouting_range(level, policy[RANGES]),
            rule_codes.SCOUTING_OUT_OF_RANGE, "정찰 가능한 거리를 벗어났습니다.")
    require(data[BALANCE] >= policy[FP_COST], rule_codes.SCOUTING_FP_REQUIRED, "정찰에 필요한 FP가 부족합니다.")
    identity = (data, field[MAP_NAME], mid, monster[INSTANCE_ID])
    attempts = read_scouting_repeat_attempts(*identity)
    chance = scouting_chance(level, tiles, attempts, policy[SUCCESS])
    success = randbelow(100) < chance
    record_scouting_attempt_result(*identity, success)
    data[BALANCE] -= policy[FP_COST]
    result = dict(monsterId=mid, mapId=field[MAP_NAME], succeeded=success, observedAt=now,
                  expiresAt=now + policy[VALID_SECONDS], fpCost=policy[FP_COST])
    if success:
        encounter = field[FIELD_SLOTS][mid][ENCOUNTER]
        band = count_band(encounter[ENEMY_COUNT], policy[COUNT_MINIMUMS])
        result[COUNT_BAND] = dict(minimumCount=band.minimum, maximumCount=band.maximum)
        result.update(riskGrade=grade(participants(db, player, world, fields, field, now), encounter),
                      riskVersion=risk[VERSION])
    return result
