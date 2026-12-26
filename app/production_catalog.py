"""제작 정책과 가방에 표시할 생산 배치의 원본을 읽는다."""

from functools import lru_cache

import yaml

from app.content_release import collect
from app.item_catalog import catalog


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
    if kind == "material":
        return policies()["material-recipes"]["items"]
    if kind == "consumable":
        return {k: catalog()["consumables"][k] for k in catalog()["consumablePolicy"]["itemIds"]}
    return catalog()["craft"]
