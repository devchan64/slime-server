"""제작 정책과 가방에 표시할 생산 배치의 원본을 읽는다."""

from app.domain import item_codes
from functools import lru_cache

import yaml

from app.content_release import collect
from app.item_catalog import catalog


PRODUCTION_RESULT = "productionResult"
PRODUCT_ID = "productId"
USAGE = "usage"
ITEM_LEVEL = "itemLevel"
PERFORMANCE_VERSION = "performanceVersion"
EQUIPMENT_USAGE = "equipment"
SUPPORTED_LEVELS = (1, 2)


def equipment_level_fields(source: dict) -> dict:
    """레벨과 성능 버전은 한 쌍이다. 이전 기록의 누락값을 현재 원장으로 추정하지 않는다."""
    level = source.get(ITEM_LEVEL)
    version = source.get(PERFORMANCE_VERSION)
    if type(level) is not int or level not in SUPPORTED_LEVELS:
        return {}
    if type(version) is not int or not 1 <= version <= 2**53 - 1:
        return {}
    return {ITEM_LEVEL: level, PERFORMANCE_VERSION: version}


def crafted_equipment_level(result: object, definition_id: str) -> dict:
    """해당 장비의 제작 결과에서 공개 가능한 두 필드만 반환한다."""
    if not isinstance(result, dict) or result.get(USAGE) != EQUIPMENT_USAGE or result.get(PRODUCT_ID) != definition_id:
        return {}
    return equipment_level_fields(result)


@lru_cache(maxsize=1)
def policies():
    files = collect()

    def read(path):
        return yaml.safe_load(files["ledger/" + path + ".yaml"])["data"]

    production = {
        name: read("items/production/" + name)
        for name in (
            "material-recipes",
            "equipment-material-recipes",
            "consumable-batch-recipes",
            "performance",
            "level-policy",
        )
    }
    production.update(
        {
            name: read("economy/" + name)
            for name in ("guild-material-prices", "refined-material-prices", "crafting-material-substitution")
        }
    )
    return production


def recipes(kind):
    if kind == item_codes.MATERIAL:
        return policies()["material-recipes"]["items"]
    if kind == item_codes.CONSUMABLE:
        return {k: catalog()["consumables"][k] for k in catalog()["consumablePolicy"]["itemIds"]}
    return catalog()["craft"]
