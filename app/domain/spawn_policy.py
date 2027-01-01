"""원장에 지정한 새 개체의 편성과 선공 안전거리를 초기 배치와 재출현에 공통 적용한다."""
from collections import Counter

from slime_engine.geometry import distance, point

from .battle_footprint import POSITION
from .field_encounter import DISPOSITION, STATE
from .game_states import MONSTER_AGGRESSIVE, MONSTER_COOLDOWN
from .spawn_count import (
    MAX_ENEMY_COUNT, MIN_ENEMY_COUNT, PLACEMENT, PLACEMENT_RANDOM, PLACEMENT_TYPE,
    positive_count, spawn_bounds,
)

MOVEMENT = "movement"
ORIGIN = "origin"
ENCOUNTER = "encounter"
INDEX = "index"
POSITIONS = "positions"
SLOT_RULES = "slotRules"
FORMATION = "formation"
FORMATIONS = "formations"
RISK = "riskLabel"
RISKS = ("CAUTION", "CHALLENGE")
MIN_GAP = "minAggressorDistance"
PASSIVE = "PASSIVE"


def resolve_slot(group, encounter, index, total):
    """편성은 새 추첨 범위만 바꾼다. 구형 심볼의 기본 인원과 종·체급은 유지한다."""
    rules = group.get(SLOT_RULES)
    if rules is not None:
        if not isinstance(rules, list) or len(rules) != total:
            raise ValueError("심볼 수와 배치 규칙 수가 다릅니다.")
        rule = rules[index]
        if not isinstance(rule, dict):
            raise ValueError("심볼 배치 규칙은 객체여야 합니다.")
        formation = encounter.get(FORMATIONS, {}).get(rule.get(FORMATION))
        if not isinstance(formation, dict) or rule.keys() - {FORMATION, DISPOSITION, MIN_GAP}:
            raise ValueError("잘못된 심볼 편성")
        disposition = rule.get(DISPOSITION, group[DISPOSITION])
        if disposition not in (MONSTER_AGGRESSIVE, PASSIVE):
            raise ValueError("잘못된 선공 성향")
        group = {**group, DISPOSITION: disposition}
        if MIN_GAP in rule:
            if disposition != PASSIVE or group[PLACEMENT][PLACEMENT_TYPE] != PLACEMENT_RANDOM:
                raise ValueError("선공 간격은 무작위 비선공 심볼에만 적용합니다.")
            group[MIN_GAP] = positive_count(rule[MIN_GAP])
        if set(formation) != {MIN_ENEMY_COUNT, MAX_ENEMY_COUNT, RISK}:
            raise ValueError("편성에는 최소·최대 인원과 위험 표식이 필요합니다.")
        maximum = spawn_bounds(encounter)[1]
        encounter = {**encounter, MIN_ENEMY_COUNT: formation[MIN_ENEMY_COUNT],
                     MAX_ENEMY_COUNT: formation[MAX_ENEMY_COUNT], RISK: formation[RISK]}
        if spawn_bounds(encounter)[1] > maximum:
            raise ValueError("전장 검증 인원 초과")
    if RISK in encounter and encounter[RISK] not in RISKS:
        raise ValueError("알 수 없는 조우 위험 표식")
    return group, encounter


def mark_spawn(monster, group, encounter):
    for key, source in ((RISK, encounter), (MIN_GAP, group)):
        if key in source:
            monster[key] = source[key]
        else:
            monster.pop(key, None)


def separated_cells(choices, group, others):
    """양쪽 중 어느 심볼이 나중에 생성되더라도 같은 간격을 요구한다."""
    constraints = []
    for other in others:
        # 대기 중인 두 개체가 서로의 이전 위치 때문에 재출현을 막지 않게 한다.
        if other.get(STATE) == MONSTER_COOLDOWN:
            continue
        if group[DISPOSITION] == MONSTER_AGGRESSIVE:
            gap = other.get(MIN_GAP)
        elif other.get(DISPOSITION) == MONSTER_AGGRESSIVE:
            gap = group.get(MIN_GAP)
        else:
            continue
        if gap:
            constraints.append((other[POSITION], gap))
    if not constraints:
        return choices
    return [(x, y) for x, y in choices if all(
        distance((x, y), point(pos)) >= gap for pos, gap in constraints)]


def place_pack(pack, siblings, population, choices):
    """최초 생성에만 같은 그룹의 선공 위치를 함께 고른다. 재출현용 대체 칸도 우선 확보한다."""
    attackers = [m for m in siblings if m[DISPOSITION] == MONSTER_AGGRESSIVE]
    if len(attackers) != 1:
        raise ValueError("간격 지정 그룹에는 선공 심볼 하나가 필요합니다.")
    attacker = attackers[0]
    others = [m for m in population if m is not pack and m is not attacker]
    free = sorted(set(choices) - {point(m[POSITION]) for m in others})
    pack_cells = separated_cells(free, pack, others)
    attack_cells = separated_cells(free, attacker, others)
    pairs = [(a, b) for a in attack_cells for b in pack_cells if distance(a, b) >= pack[MIN_GAP]]
    if not pairs:
        raise ValueError("선공 간격을 확보할 배치 칸이 없습니다.")
    attack_options = Counter(b for _, b in pairs)
    pack_options = Counter(a for a, _ in pairs)

    def priority(pair):
        a, b = pair
        lacks_spare = attack_options[b] < 2 or pack_options[a] < 2
        return lacks_spare, distance(a, point(attacker[POSITION])), distance(b, point(pack[POSITION]))

    for monster, (x, y) in zip((attacker, pack), min(pairs, key=priority)):
        monster[POSITION] = dict(column=x, row=y)
        monster[MOVEMENT][ORIGIN] = monster[POSITION].copy()
