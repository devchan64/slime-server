"""필드 자원 탐색과 개인 정찰 결과. 관측 결과는 요청자 영수증에만 저장한다."""
from app.domain import world_gear
from app.domain.battle_stats import ATTACK_PERCENT, BODY, SUPPORT_LEVEL, monster_attack, support_percent
from functools import lru_cache
from secrets import randbelow

import yaml

from app import rule_codes, world_commands
from app.content_release import collect
from app.monster_profiles import profiles
from app.monster_knowledge import RISK_INPUT
from app.postgres_game_inventory import catalog
from app.postgres_game_points import recover
from app.domain.player_precision import total_growth_cost
from app.domain.field_terrain import CELLS
from app.hunt_drops import MATERIALS, MATERIAL_ID
from app.player_rest import PENDING
from app.postgres_game_scouting_history import (
    read_scouting_repeat_attempts,
    record_scouting_attempt_result,
)
from slime_engine.geometry import COLUMN, ROW, grid_distance, point
from slime_engine.field_encounter import (
    BASE_RANGE, RANGE_PER_LEVEL, count_band, exploration_chance, exploration_range, risk_grade,
    scouting_chance, scouting_range, within_field_range,
)
from app.domain.battle_footprint import POSITION
from app.domain.spawn_count import ENEMY_COUNT
from app.story_first_hunt import encounter_count
from app.domain.field_encounter import FIELD_SLOTS, INSTANCE_ID, STATE, find_monster
from app.domain.field_points import BALANCE
from app.domain.player import DATA, VERSION
from app.combat_stats import SKILLS
from slime_engine.field_spawn import in_safe_zone
from app.domain.vitality import SPAWN
from app.rule_errors import require
from app.domain import game_states, world_research
from app.field_monster_view import SPECIES_ID
from app.domain.health_precision import read_health_hundredths
from app.domain.rewards import COINS, apply_currency_reward


from app.domain.player_precision import ATTRIBUTES
from app.learning_policy import SKILL_BASELINES

RISK_ATTRIBUTES = "attributeIds"
RISK_SKILLS = "skillIds"
ATTRIBUTE_BASELINES = "attributeGrowthBaselines"
RATIO_DENOMINATOR = "ratioDenominator"
GRADE_BOUNDARIES = "gradeBoundaries"
RISK_GRADES = ("LOW", "EVEN", "HIGH")
HIGHEST_RISK = "VERY_HIGH"
UNKNOWN_RISK = "UNKNOWN"
REWARDS = "rewards"
SKILL_ID = "skillId"
EXPLORATION_COOLDOWNS = "explorationCooldowns"
SUCCESS_COOLDOWN = "successCooldownSeconds"
FAILURE_COOLDOWN = "failureCooldownSeconds"
MINERAL = "mineral"
QUANTITY = "quantity"
MONEY_AMOUNT = "moneyP"
MATERIAL_REWARD = "material"
MONEY_REWARD = "money"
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
COUNT_BAND = "countBand"
COUNT_MINIMUMS = "countBandMinimums"


EXPLORATION_LEDGER = "exploration.yaml"
SCOUTING_LEDGER = "scouting.yaml"
DEFAULT_EXPLORATION_RANGE = {BASE_RANGE: 1, RANGE_PER_LEVEL: 1}


@lru_cache(maxsize=1)
def rules():
    files = collect()

    def read(name):
        return yaml.safe_load(files["ledger/skills/" + name])["data"]

    risk = read("scouting-risk.yaml")
    skills = catalog()["skillIndex"]["includes"]["skills"]
    initial = {key: int(read(skills[key])["initial"]) for key in risk[RISK_SKILLS]}
    exploration = {**DEFAULT_EXPLORATION_RANGE, **read(EXPLORATION_LEDGER)}
    return exploration, read(SCOUTING_LEDGER), risk, initial


def exploration_options(skills: dict) -> dict:
    """화면과 명령이 같은 거리와 확률을 사용한다. 미습득 자원은 거리와 성공률을 0으로 표시한다."""
    policy = rules()[0]
    options = {}
    for kind, spec in policy[REWARDS].items():
        skill = spec[SKILL_ID]
        level = skills.get(skill, 0)
        available = level >= policy[MINIMUM_USE_LEVEL]
        options[kind] = dict(
            skillId=skill,
            skillAvailable=available,
            range=exploration_range(level, policy) if available else 0,
            successPercent=exploration_chance(level, policy) if available else 0,
        )
    return dict(fpCost=policy[FP_COST], literacyRequired=policy[LITERACY_REQUIRED], options=options)


def scouting_options(skills: dict, data: dict | None = None) -> dict:
    """명령과 같은 거리표를 사용한다. 이전 클라이언트에 제공하는 구간은 원장과 분리한다."""
    policy = rules()[1]
    level = skills.get(SCOUTING, 0)
    minimum = policy[MINIMUM_USE_LEVEL]
    ranges = world_gear.scout_ranges(data or {}, policy[RANGES])
    return dict(
        minimumUseLevel=minimum,
        literacyRequired=policy[LITERACY_REQUIRED],
        fpCost=policy[FP_COST],
        range=scouting_range(level, ranges) if level >= minimum else 0,
        ranges=[dict(row) for row in ranges],
    )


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


def _grant_exploration_reward(data: dict, kind: str, spec: dict) -> dict:
    """탐색에 성공한 플레이어의 재고 또는 잔액을 갱신하고 영수증 항목을 반환한다."""
    if kind == MINERAL:
        stock = data.setdefault(MATERIALS, {})
        item = spec[MATERIAL_ID]
        stock[item] = stock.get(item, 0) + spec[QUANTITY]
        return dict(kind=MATERIAL_REWARD, itemId=item, quantity=spec[QUANTITY])

    data[COINS] = apply_currency_reward(data[COINS], spec[MONEY_AMOUNT])
    return dict(kind=MONEY_REWARD, amountP=spec[MONEY_AMOUNT])


def explore(data, field, pos, kind, now):
    """조건을 모두 통과하면 FP를 차감한다. 추첨에 실패해도 해당 자원과 위치에 대기시간이 남는다."""
    policy = rules()[0]
    require(point(pos) in field[CELLS], rule_codes.EXPLORATION_TARGET_BLOCKED, "통행 가능한 셀을 지정하세요.")
    require(not safe(field, pos), rule_codes.SKILL_SAFE_ZONE, "안전지대 밖에서 탐색하세요.")
    spec = policy[REWARDS][kind]
    skills = data[SKILLS]
    level = skills.get(spec[SKILL_ID], 0)
    require(level >= policy[MINIMUM_USE_LEVEL] and skills.get(LITERACY, 0) >= policy[LITERACY_REQUIRED],
            rule_codes.EXPLORATION_SKILL_REQUIRED, "탐색과 문해 레벨을 확인하세요.")
    require(within_field_range(data[POSITION], pos, exploration_range(level, policy)),
            rule_codes.EXPLORATION_OUT_OF_RANGE, "탐색 가능한 거리를 벗어났습니다.")

    key = f"{field[MAP_NAME]}:{kind}:{pos[COLUMN]}:{pos[ROW]}"
    history = {k: v for k, v in data.get(EXPLORATION_COOLDOWNS, {}).items() if v > now}
    require(key not in history, rule_codes.EXPLORATION_COOLDOWN, "재탐색 대기시간이 남아 있습니다.")
    cost = policy[FP_COST]
    require(data[BALANCE] >= cost, rule_codes.FP_REQUIRED, "탐색에 필요한 FP가 부족합니다.")

    data[BALANCE] -= cost
    success = randbelow(100) < exploration_chance(level, policy)
    history[key] = now + policy[SUCCESS_COOLDOWN if success else FAILURE_COOLDOWN]
    data[EXPLORATION_COOLDOWNS] = history
    reward = _grant_exploration_reward(data, kind, spec) if success else None
    return dict(mapId=field[MAP_NAME], position=pos, resourceKind=kind, succeeded=success,
                fpCost=cost, nextAttemptAt=history[key], reward=reward)


def cumulative(level: int) -> int:
    return total_growth_cost(level)


def observation_baselines(data):
    """정찰과 이관 보고서에 같은 시작값을 사용하고 새 선행 지식은 합산하지 않는다."""
    _, _, risk, initial = rules()
    bases = data.get(ATTRIBUTE_BASELINES, {})
    learned = data.get(SKILL_BASELINES, {})
    return {
        ATTRIBUTES: {key: bases.get(key, 1) for key in risk[RISK_ATTRIBUTES]},
        SKILLS: {key: learned.get(key, initial[key]) for key in risk[RISK_SKILLS] if key in data[SKILLS]},
    }


def combat_points(data):
    bases = observation_baselines(data)
    steps = sum(data[ATTRIBUTES][key] - start for key, start in bases[ATTRIBUTES].items())
    return cumulative(steps) + sum(cumulative(data[SKILLS][key] - start) for key, start in bases[SKILLS].items())


def enemy_points(encounter):
    _, variants, species = profiles()
    if encounter.get("skillVariantId"):
        profile = variants[encounter["skillVariantId"]]
        return combat_points(profile.get(RISK_INPUT, profile))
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


def grade(team, encounter) -> str:
    """쓰러졌거나 회복을 기다리는 팀원은 아군 전력에서 제외한다."""
    risk = rules()[2]
    allies = sum(
        combat_points(member) for member in team
        if read_health_hundredths(member) > 0 and not member.get(PENDING)
    )
    enemies = encounter[ENEMY_COUNT] * enemy_points(encounter)
    return risk_grade(
        allies, enemies, denominator=risk[RATIO_DENOMINATOR],
        boundaries=risk[GRADE_BOUNDARIES], grades=RISK_GRADES,
        highest=HIGHEST_RISK, unknown=UNKNOWN_RISK,
    )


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
    require(tiles <= scouting_range(level, world_gear.scout_ranges(data, policy[RANGES])),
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
        template = field[FIELD_SLOTS][mid][ENCOUNTER]
        world_research.observe(data, field, template[SPECIES_ID], field[MAP_NAME], monster[INSTANCE_ID], now, monster=monster)
        encounter = template | {ENEMY_COUNT: encounter_count(data, field[MAP_NAME], monster, template)}
        band = count_band(encounter[ENEMY_COUNT], policy[COUNT_MINIMUMS])
        result[COUNT_BAND] = dict(minimumCount=band.minimum, maximumCount=band.maximum)
        result.update(riskGrade=grade(participants(db, player, world, fields, field, now), encounter),
                      riskVersion=risk[VERSION])
    return result
