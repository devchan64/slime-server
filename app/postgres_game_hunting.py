"""시즌 첫 처치 후 FP를 쓰는 대체 사냥. 실제 전투와 처치 기록은 생성하지 않는다."""
from functools import lru_cache
import yaml

from app.content_release import collect
from app.postgres_game_achievements import has_completed_species_hunt, prepare
from app.postgres_game_monsters import profiles
from app.postgres_game_observation import enemy_points
from app.postgres_game_points import recover
from app.rule_errors import require


@lru_cache(maxsize=1)
def release():
    files = collect()

    def read(path):
        return yaml.safe_load(files["ledger/" + path])["data"]

    index = read("monster_encounters/index.yaml")
    encounters = {k: read("monster_encounters/" + v) for k,v in index["includes"]["encounters"].items()}
    drops = read("monsters/drops.yaml")
    materials = {k: read("monsters/" + v) for k,v in drops["includes"]["species"].items()}
    return index["version"], encounters, drops["version"], materials, read("monsters/dissection.yaml")


def adjusted(drop, species, level):
    policy = release()[4]
    difficulty = policy["difficultyBySpecies"][species]
    values = policy["efficiencyBasisPointsByDifficulty"][str(difficulty)]
    rate = values[min(level, len(values)-1)]
    return dict(drop, materials=[dict(item, chanceBasisPoints=item["chanceBasisPoints"] * rate // 10000)
                                 for item in drop["materials"]])


def quote(key):
    version, encounters, _, _, _ = release()
    encounter = encounters.get(key)
    require(encounter, "INVALID_ENCOUNTER", "등록된 조우를 선택하세요.")
    species = encounter["speciesId"]
    cost = enemy_points(dict(speciesId=species))
    return dict(policyVersion=1, encounterId=key, encounterCatalogVersion=version, speciesId=species,
                monsterReferenceVersion=2, csp=cost, enemyCount=encounter["enemyCount"],
                fpCost=cost * encounter["enemyCount"])


def listing(data, now):
    prepare(data)
    recover(data, now)
    result = []
    for key, encounter in release()[1].items():
        q = quote(key)
        unit = profiles()[2][q["speciesId"]]
        eligible = has_completed_species_hunt(data, q["speciesId"])
        reason = None
        if data["mode"] not in ("FIELD", "AWAY") or data.get("battleId"):
            reason = "INVALID_STATE"
        elif not eligible:
            reason = "FIRST_HUNT_REQUIRED"
        elif data["fp"] < q["fpCost"]:
            reason = "INSUFFICIENT_FP"
        result.append(dict(q, skillVariantId=encounter.get("skillVariantId"),
                           nameTranslations=dict(ko=unit["name"], en=unit["englishName"]),
                           eligible=eligible, available=reason is None, unavailableReason=reason))
    return dict(playerVersion=data["version"], fp=data["fp"], encounters=result)


def hunt(data, key, now, rid):
    from app.postgres_game_combat import loot

    prepare(data)
    require(data["mode"] in ("FIELD", "AWAY"), "INVALID_STATE", "필드에서 대체 사냥을 실행하세요.")
    q = quote(key)
    species = q["speciesId"]
    require(has_completed_species_hunt(data, species), "FIRST_HUNT_REQUIRED", "해당 종을 먼저 사냥하세요.")
    recover(data, now)
    require(data["fp"] >= q["fpCost"], "INSUFFICIENT_FP", "대체 사냥에 필요한 FP가 부족합니다.")
    _, _, version, drops, policy = release()
    level = data["skills"].get(policy["skillId"], 0)
    context = dict(id=rid, drops=adjusted(drops[species], species, level),
                   units=[dict(id=f"substitute:{i}", side="enemy", hp=0) for i in range(q["enemyCount"])])
    materials = loot(context, "WIN")["materials"]
    data["fp"] -= q["fpCost"]
    data["lastUserActivityAt"] = now
    stock = data.setdefault("materials", {})
    for item in materials:
        name = item["materialId"]
        stock[name] = stock.get(name, 0) + item["quantity"]
    return dict(substituteHunt=dict(q, dropCatalogVersion=version, dissectionPolicyVersion=policy["version"],
                materials=materials, fpConsumed=q["fpCost"], fpRemaining=data["fp"], playerVersion=data["version"]+1))
