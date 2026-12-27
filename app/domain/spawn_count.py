"""필드 심볼마다 최초 배치와 재출현 때만 조우 인원을 확정한다."""

from random import Random, randint

PLACEMENT = "placement"
PLACEMENT_TYPE = "type"
PLACEMENT_RANDOM = "RANDOM"
COUNT = "count"
ENEMY_COUNT = "enemyCount"
MIN_ENEMY_COUNT = "minEnemyCount"
MAX_ENEMY_COUNT = "maxEnemyCount"


def positive_count(value: object) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("조우 인원은 양의 정수여야 합니다.")
    return value


def spawn_bounds(encounter: dict) -> tuple[int, int]:
    """양쪽 경계가 모두 없는 이전 원장만 대체 사냥의 고정 인원으로 읽는다."""
    fixed = positive_count(encounter[ENEMY_COUNT])
    if MIN_ENEMY_COUNT not in encounter and MAX_ENEMY_COUNT not in encounter:
        return fixed, fixed
    minimum = positive_count(encounter.get(MIN_ENEMY_COUNT))
    maximum = positive_count(encounter.get(MAX_ENEMY_COUNT))
    if minimum > maximum:
        raise ValueError("조우 최소 인원이 최대 인원보다 큽니다.")
    return minimum, maximum


def roll_spawn_count(encounter: dict, *, rng: Random | None = None) -> int:
    """검수 시 독립 난수기를 전달하면 실제 스폰과 같은 범위로 반복 실험할 수 있다."""
    minimum, maximum = spawn_bounds(encounter)
    if minimum == maximum:
        return minimum
    draw = randint if rng is None else rng.randint
    return draw(minimum, maximum)


def spawned_enemy_count(monster: dict, encounter: dict) -> int:
    """이미 생성한 심볼은 원장 변경 후에도 보존한다. 구형 저장본은 재추첨하지 않는다."""
    if ENEMY_COUNT in monster:
        return positive_count(monster[ENEMY_COUNT])
    return positive_count(encounter[ENEMY_COUNT])
