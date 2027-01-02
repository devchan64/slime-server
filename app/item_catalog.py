"""장비·소모품·재료·지식 카드 원본을 교차 검증해 읽기 전용으로 공유한다."""

from functools import lru_cache

import yaml

from app.domain.knowledge import KNOWLEDGE
from app.domain.skill_growth import SKILLS

from app.domain.starter_equipment import EQUIPMENT_INDEX, LEDGER_DATA, TRACE_STARTER, WORLD_STARTER
from app.domain.swordplay import current_actions
from app.domain.equipment_slots import REQUIRED_TOOL, TOOL, ITEM_SLOT
from app.content_release import ROOT, collect
from app.local_world_release import apply_local_world
from app.domain.action_points import ACTION_POINTS


SKILL_CARD_PATH = "ledger/items/skillcards.yaml"
CARD_DEFINITIONS = "cards"
TRACE_STARTER_PATH = "equipment/trace-starter.yaml"


@lru_cache(maxsize=1)
def cards() -> dict:
    """스토리 지급과 서점 구매가 같은 버전의 카드 정의를 참조한다."""
    return yaml.safe_load(collect()[SKILL_CARD_PATH])[LEDGER_DATA][CARD_DEFINITIONS]


@lru_cache(maxsize=1)
def catalog():
    return load_catalog(apply_local_world(ROOT, collect()))


def load_catalog(files):
    """편집 후보는 현재 실행 원장 캐시와 섞지 않고 전달받은 파일로만 검사한다."""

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
    for key in read(EQUIPMENT_INDEX)["closedSupplyItemIds"]:
        items.pop(key, None)
    starter = read(TRACE_STARTER_PATH)
    actions = current_actions(yaml.safe_load(files["ledger/skills/actions.yaml"])["data"]["actions"])
    tools = {key for key, item in (items | starter).items() if item[ITEM_SLOT] == TOOL}
    for action_id, action in actions.items():
        if REQUIRED_TOOL in action and action[REQUIRED_TOOL] not in tools:
            raise ValueError(f"등록된 도구가 필요한 동작입니다: {action_id}")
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
        WORLD_STARTER: read(EQUIPMENT_INDEX).get(WORLD_STARTER, {}),
        TRACE_STARTER: starter,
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
        "actions": actions,
    }


def learned_card_subject(data: dict, subject: str) -> bool:
    """별도 교습 지식은 일반 성장 목록에 없으므로 지식 원장도 확인한다."""
    return subject in data[SKILLS] or subject in data.get(KNOWLEDGE, {})
