"""서버 배포본에 고정한 NPC·시설·재료 참조."""
from types import SimpleNamespace
from typing import Annotated

import yaml
from pydantic import StringConstraints

from app.content_release import collect
from app.postgres_game_city import facilities
from app.item_catalog import cards, learned_card_subject
from app.postgres_game_inventory import catalog

CityCatalogIdentifier = Annotated[str, StringConstraints(pattern=r'^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$')]
CityCatalogDisplayName = Annotated[str, StringConstraints(min_length=1, pattern=r'\S')]


def read_catalog(path):
    files = collect()
    name = "ledger/" + path.parent.name + "/" + path.name
    doc = yaml.safe_load(files[name])["data"]
    for category, items in doc.pop("includes", {}).items():
        doc[category] = {k: yaml.safe_load(files[f"ledger/{path.parent.name}/{v}"])["data"] for k,v in items.items()}
    return doc


def npc_definitions():
    files = collect()
    index = yaml.safe_load(files["ledger/npcs/index.yaml"])["data"]
    return {k: SimpleNamespace(**yaml.safe_load(files["ledger/npcs/" + path])["data"])
            for k,path in index["includes"]["npcs"].items()}


CITY_FACILITY_CATALOG = SimpleNamespace(cities={f["cityId"] for f in facilities().values()})
NPC_DEFINITION_CATALOG = SimpleNamespace(npcs=npc_definitions())
MATERIAL_DEFINITION_CATALOG = SimpleNamespace(materials={k: SimpleNamespace(**v) for k,v in catalog()["materials"].items()})
REFINED_MATERIAL_DEFINITIONS = catalog()["refinedMaterials"]
SKILL_CARD_CATALOG = SimpleNamespace(cards={k: SimpleNamespace(**v) for k,v in cards().items()})


def resolve_city_facility(key):
    if key not in facilities():
        raise ValueError("등록된 도시 시설을 확인하세요.")
    return SimpleNamespace(**facilities()[key])


def resolve_npc_facility(npc, facility):
    spec = NPC_DEFINITION_CATALOG.npcs.get(npc)
    if not spec or spec.facilityId != facility:
        raise ValueError("시설 소속 NPC를 확인하세요.")
    return spec


def read_stored_skill_cards(data):
    return data.get("skillCards", {})


def store_player_skill_card(data, key, source, source_id, now):
    spec = cards()[key]
    if key in read_stored_skill_cards(data) or learned_card_subject(data, spec["grantsSkill"]):
        raise ValueError("이미 보유한 지식 또는 카드입니다.")
    data.setdefault("skillCards", {})[key] = dict(source=source, sourceId=source_id, acquiredAt=now, definitionSnapshot=spec)
