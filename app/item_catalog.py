"""장비·소모품·재료 원본을 교차 검증해 읽기 전용으로 공유한다."""

from functools import lru_cache

import yaml

from app.domain.swordplay import current_actions
from app.content_release import collect
from app.domain.action_points import ACTION_POINTS


@lru_cache(maxsize=1)
def catalog():
    files = collect()

    def read(path):
        return yaml.safe_load(files["ledger/items/" + path])["data"]

    def entries(folder, index, group):
        refs = read(folder + "/" + index)["includes"][group]
        return {key: read(folder + "/" + path) for key, path in refs.items()}

    collections = entries("refining", "catalog.yaml", "collections")
    refined = {
        output["materialId"]: dict(output, grade=grade)
        for item in collections.values()
        for grade, output in item["outputs"].items()
    }
    items = entries("equipment", "index.yaml", "items")
    for key in read("equipment/index.yaml")["closedSupplyItemIds"]:
        items.pop(key, None)
    goods = entries("consumables", "index.yaml", "consumables")
    raw = entries("materials", "index.yaml", "materials")
    for item in [*items.values(), *goods.values()]:
        for part in item["recipe"]:
            key = part["materialId"]
            if key not in raw and key not in refined:
                raise ValueError(f"등록되지 않은 제작 재료 {key}")
    return {
        "materials": raw,
        "refinedMaterials": refined,
        "consumables": goods,
        "craft": items,
        "collections": collections,
        "refining": read("refining/policy.yaml"),
        "citySizes": read("refining/cities.yaml"),
        "refiningVersion": read("refining/catalog.yaml")["version"],
        "craftPolicy": read("equipment/craft.yaml"),
        "consumablePolicy": read("consumables/craft-policy.yaml"),
        "repair": read("equipment/repair.yaml"),
        "wear": read("equipment/wear.yaml"),
        "legacyWeights": {
            (r["definitionId"], r["definitionVersion"]): r["weightG"]
            for r in read("equipment/legacy-weights.yaml")["entries"]
        },
        ACTION_POINTS: read("equipment/action-points.yaml"),
        "firstAid": yaml.safe_load(files["ledger/skills/first-aid.yaml"])["data"],
        "skillIndex": yaml.safe_load(files["ledger/skills/index.yaml"])["data"],
        "actions": current_actions(yaml.safe_load(files["ledger/skills/actions.yaml"])["data"]["actions"]),
    }
