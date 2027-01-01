"""성장 비용과 잔고 처리. 저장과 버전 증가는 명령 발행 시 한 번만 수행한다."""
from app.domain import achievement_codes
from app import rule_codes
from app.domain import game_states
from app.domain.skill_growth import growth_shortfalls, INCLUDES
from app.domain.skill_loadout import SKILL_INDEX
from app.rule_errors import RuleError, require
from app.postgres_game_inventory import catalog
from app.domain.player_precision import ATTRIBUTES as ATTRIBUTE_GROUP, PLAYER_ATTRIBUTE_FIELD_NAMES, capture_attribute_precision
from app.combat_stats import SKILLS

from app.domain.player_precision import growth_cost, GROWTH_COST_DIVISOR as GROWTH_COST_DIVISOR

SKILL_POINTS = "sp"
CHARACTER_POINTS = "cp"


ATTRIBUTES = PLAYER_ATTRIBUTE_FIELD_NAMES
SKILL_BASELINES = "skillGrowthBaselines"
ATTRIBUTE_BASELINES = "attributeGrowthBaselines"

def validate_cp(data):
    if any(type(data[k]) is not int or data[k] < 0 for k in (CHARACTER_POINTS, "cpGeneral", "cpSeasonal")):
        raise ValueError("일반·시즌 CP 잔고는 0 이상의 정수여야 합니다.")
    if data[CHARACTER_POINTS] != data["cpGeneral"] + data["cpSeasonal"]:
        raise ValueError("CP 합계가 일반·시즌 잔고와 일치하지 않습니다.")


def grant_cp(data, amount, scope):
    validate_cp(data)
    if type(amount) is not int or amount <= 0 or scope not in (achievement_codes.GENERAL, achievement_codes.SEASONAL):
        raise ValueError("CP 지급량 또는 분류가 올바르지 않습니다.")
    data["cpGeneral" if scope == achievement_codes.GENERAL else "cpSeasonal"] += amount
    data[CHARACTER_POINTS] += amount


def spend_cp(data, amount):
    validate_cp(data)
    if type(amount) is not int or amount <= 0:
        raise ValueError("CP 소비량은 양의 정수여야 합니다.")
    require(data[CHARACTER_POINTS] >= amount, rule_codes.INSUFFICIENT_CP, "CP가 부족합니다.")
    seasonal = min(data["cpSeasonal"], amount)
    data["cpSeasonal"] -= seasonal
    data["cpGeneral"] -= amount - seasonal
    data[CHARACTER_POINTS] -= amount
    return dict(general=amount-seasonal, seasonal=seasonal)


def allocate(data, attribute):
    require(attribute in ATTRIBUTES, rule_codes.INVALID_ATTRIBUTE, "분배할 능력치를 선택하세요.")
    _grow(data, "attributes", attribute)


def next_skill_shortfalls(data: dict, skill: str) -> dict:
    """성장 직전의 영구 능력치와 습득 기록만 사용한다. 기존 숙련은 소급 회수하지 않는다."""
    return growth_shortfalls(catalog()[SKILL_INDEX], skill, data[SKILLS][skill] + 1,
                             data[ATTRIBUTE_GROUP], data[SKILLS])


def grow_skill(data, skill):
    require(skill in catalog()[SKILL_INDEX][INCLUDES][SKILLS] and skill in data[SKILLS], rule_codes.INVALID_SKILL, "성장시킬 스킬을 선택하세요.")
    _grow(data, SKILLS, skill)


def growth_count(data, category, skill=None):
    """CP는 합산, 스킬 지정 시에는 해당 스킬의 성장 횟수만 반환한다."""
    require(category in (ATTRIBUTE_GROUP, SKILLS), rule_codes.INVALID_PROGRESSION, "성장 분류가 올바르지 않습니다.")
    capture_attribute_precision(data)
    attributes = list(data[ATTRIBUTE_GROUP].values())
    require(all(type(level) is int and level >= 1 for level in attributes),
            rule_codes.INVALID_PROGRESSION, "성장 저장 상태가 올바르지 않습니다.")
    if category == ATTRIBUTE_GROUP:
        # 기존 저장본은 전 능력치를 1로 시작했다.
        current_attribute_baselines = data.get(ATTRIBUTE_BASELINES, dict.fromkeys(ATTRIBUTES, 1))
        require(isinstance(current_attribute_baselines, dict) and current_attribute_baselines.keys() == data[ATTRIBUTE_GROUP].keys()
                and all(type(current_start_level) is int and 1 <= current_start_level <= data[ATTRIBUTE_GROUP][current_attribute_name]
                        for current_attribute_name, current_start_level in current_attribute_baselines.items()),
                rule_codes.INVALID_PROGRESSION, "시작 능력치가 올바르지 않습니다.")
        return sum(attributes) - sum(current_attribute_baselines.values())
    require(skill is None or skill in data[SKILLS], rule_codes.INVALID_SKILL, "보유 스킬을 선택하세요.")
    counts = skill_growth_counts(data)
    return sum(counts.values()) if skill is None else counts[skill]


def skill_growth_counts(data: dict) -> dict[str, int]:
    """시작 레벨을 제외한 성장 횟수를 보유 스킬마다 한 번씩 계산한다."""
    counts = {}
    for key, level in data[SKILLS].items():
        # 직전 저장 계약은 모든 스킬을 1레벨로 지급했다.
        baseline = data.get(SKILL_BASELINES, {}).get(key, 1)
        require(type(baseline) is int and baseline >= 0
                and type(level) is int and level >= baseline,
                rule_codes.INVALID_PROGRESSION, "성장 저장 상태가 올바르지 않습니다.")
        counts[key] = level - baseline
    return counts


def growth_quotes(data: dict) -> dict:
    """화면 표시용 비용은 정밀도 손실 없이 전달한다. 결제 시에는 최신 상태로 다시 계산한다."""
    def quote(count: int) -> dict:
        return dict(count=count, cost=str(growth_cost(count)))

    return dict(
        attributes=quote(growth_count(data, ATTRIBUTE_GROUP)),
        skills={key: quote(count) for key, count in skill_growth_counts(data).items()},
    )


def _grow(data, category, key):
    require(data["name"] is not None, rule_codes.PLAYER_REQUIRED, "먼저 플레이어를 생성하세요.")
    require(data["mode"] in (game_states.PLAYER_LOBBY, game_states.PLAYER_FIELD) and not data.get("battleId"),
            rule_codes.INVALID_STATE, "탐색 중 또는 로비에서 CP를 분배하세요.")
    validate_cp(data)
    is_skill = category == SKILLS
    count = growth_count(data, category, key if is_skill else None)
    currency = SKILL_POINTS if is_skill else CHARACTER_POINTS
    balance = data[currency]
    require(type(balance) is int and balance >= 0, rule_codes.INVALID_PROGRESSION, "성장 저장 상태가 올바르지 않습니다.")
    code = rule_codes.INSUFFICIENT_SP if is_skill else rule_codes.INSUFFICIENT_CP
    message = "SP가 부족합니다." if is_skill else "CP가 부족합니다."
    cost = growth_cost(count)
    require(balance >= cost, code, message)
    if is_skill:
        missing = next_skill_shortfalls(data, key)
        if missing:
            details = ", ".join(f"{name} {value['current']}/{value['required']}" for name, value in missing.items())
            messages = {
                "ko": f"다음 레벨의 성장 조건을 확인하세요. {details}",
                "en": f"Requirements for the next level (current/required): {details}",
            }
            raise RuleError(rule_codes.SKILL_GROWTH_REQUIRED, messages["ko"], messages=messages)
        data[SKILL_POINTS] -= cost
    else:
        spend_cp(data, cost)
    data[category][key] += 1
