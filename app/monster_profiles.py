"""월드 적재와 전투 시작에 동일한 종·변형 정의를 적용한다."""

from functools import lru_cache

import yaml

from app.content_release import collect
from app.postgres_game_inventory import catalog


GIANT_SPECIES = "giant"
LONGSWORD_CATEGORY = "longsword"


@lru_cache(maxsize=1)
def profiles():
    files = collect()

    def read(name):
        return yaml.safe_load(files["ledger/monsters/" + name])["data"]

    base = read("skills.yaml")
    variants = read("skill-variants.yaml")
    definitions = read("index.yaml")["includes"]["monsters"]
    if base["version"] != 1 or variants["version"] != 1 or set(base["profiles"]) != set(definitions):
        raise ValueError("몬스터 스킬 원장 버전과 종별 등록 범위를 확인하세요.")
    rules = catalog()
    for entry in [*base["profiles"].values(), *variants["variants"].values()]:
        skills = entry["skills"]
        attrs = entry.get("attributes", entry)
        weapon = entry.get("weaponDefinitionId")
        if not skills or any(
            k not in rules["skillIndex"]["includes"]["skills"] or type(v) is not int or v < 0
            for k, v in skills.items()
        ):
            raise ValueError("몬스터 보유 스킬과 레벨을 확인하세요.")
        if attrs["spirit"] < 1 or (
            any(skills.get(k) for k in ("fire_magic", "ice_magic", "healing_magic"))
            and min(attrs["spirit"], attrs.get("intellect", 2)) < 2
        ):
            raise ValueError("몬스터 주문 능력치를 확인하세요.")
        if bool(weapon) != bool(skills.get("longsword_technique")) or (
            weapon
            and (entry.get("baseSpecies") != GIANT_SPECIES or rules["craft"][weapon]["category"] != LONGSWORD_CATEGORY)
        ):
            raise ValueError("몬스터 무기와 검술 조합을 확인하세요.")
    return base["profiles"], variants["variants"], {k: read(v) for k, v in definitions.items()}


def validate_encounters(encounters):
    base, variants, _ = profiles()
    for encounter in encounters.values():
        species = encounter["speciesId"]
        variant = encounter.get("skillVariantId")
        if species not in base or (
            variant is not None and variants.get(variant, {}).get("baseSpecies") != species
        ):
            raise ValueError("조우의 종과 스킬 변형을 확인하세요.")
