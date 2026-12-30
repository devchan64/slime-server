"""일반 전투와 대리 사냥이 공유하는 드롭 보정 규칙."""

from collections.abc import Callable
from functools import lru_cache

import yaml

from slime_engine.costs import BASIS_POINTS, scale_amount

from app.content_release import collect
from app.domain.world_drops import LOSS_THRESHOLD as SURRENDER_LOSS_CHANCE

DIFFICULTY_BY_SPECIES = "difficultyBySpecies"
EFFICIENCY_BY_DIFFICULTY = "efficiencyBasisPointsByDifficulty"
MATERIALS = "materials"
MATERIAL_ID = "materialId"
MINIMUM_QUANTITY = "minimum"
MAXIMUM_QUANTITY = "maximum"
DROP_CHANCE = "chanceBasisPoints"
FIXED_DROP_CHANCE = "fixedDropChance"


@lru_cache(maxsize=1)
def release():
    files = collect()

    def read(path):
        return yaml.safe_load(files["ledger/" + path])["data"]

    index = read("monster_encounters/index.yaml")
    encounters = {k: read("monster_encounters/" + v) for k, v in index["includes"]["encounters"].items()}
    drops = read("monsters/drops.yaml")
    materials = {k: read("monsters/" + v) for k, v in drops["includes"]["species"].items()}
    return index["version"], encounters, drops["version"], materials, read("monsters/dissection.yaml")


def material_chance(item: dict, dissection_rate: int) -> int:
    """기존 원장과 저장 전투는 고정 확률을 명시하지 않으면 해체 배율을 유지한다."""
    fixed = item.get(FIXED_DROP_CHANCE, False)
    if type(fixed) is not bool:
        raise ValueError("재료의 고정 드롭 여부는 참 또는 거짓이어야 합니다.")
    if fixed:
        return item[DROP_CHANCE]
    return scale_amount(item[DROP_CHANCE], dissection_rate)


def adjusted(drop: dict, species: str, level: int, *, policy=None) -> dict:
    """숙련도가 표 범위를 넘으면 마지막 배율을 적용하고 원본 드롭 표는 유지한다."""
    if policy is None:
        policy = release()[4]
    difficulty = policy[DIFFICULTY_BY_SPECIES][species]
    rates = policy[EFFICIENCY_BY_DIFFICULTY][str(difficulty)]
    rate = rates[min(level, len(rates) - 1)]
    return dict(
        drop,
        materials=[
            dict(item, chanceBasisPoints=material_chance(item, rate))
            for item in drop[MATERIALS]
        ],
    )


def roll_material(item: dict, *, surrendered: bool, draw: Callable[[int], int]) -> tuple[int, int]:
    """기록할 최초 추첨값과 최종 수량을 반환한다. 획득 성공 후에만 수량과 항복 손실을 추첨한다."""
    roll = draw(BASIS_POINTS)
    if roll >= item[DROP_CHANCE]:
        return roll, 0
    minimum = item[MINIMUM_QUANTITY]
    quantity = minimum + draw(item[MAXIMUM_QUANTITY] - minimum + 1)
    if surrendered:
        quantity -= sum(draw(BASIS_POINTS) < SURRENDER_LOSS_CHANCE for _ in range(quantity))
    return roll, quantity
