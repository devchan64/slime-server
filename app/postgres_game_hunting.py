"""시즌 첫 처치 후 FP를 쓰는 대체 사냥. 실제 전투와 처치 기록은 생성하지 않는다."""
from app.hunt_drops import (
    release as release,
    adjusted as adjusted,
)
from app import rule_codes
from slime_core import game_states

from app.postgres_game_achievements import has_completed_species_hunt, prepare
from app.monster_profiles import profiles
from app.postgres_game_observation import enemy_points
from app.postgres_game_points import recover
from app.rule_errors import require


def quote(key):
    version, encounters, _, _, _ = release()
    encounter = encounters.get(key)
    require(encounter, rule_codes.INVALID_ENCOUNTER, "등록된 조우를 선택하세요.")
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
        if data["mode"] not in (game_states.PLAYER_FIELD, "AWAY") or data.get("battleId"):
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
    require(data["mode"] in (game_states.PLAYER_FIELD, "AWAY"), rule_codes.INVALID_STATE, "필드에서 대체 사냥을 실행하세요.")
    q = quote(key)
    species = q["speciesId"]
    require(has_completed_species_hunt(data, species), rule_codes.FIRST_HUNT_REQUIRED, "해당 종을 먼저 사냥하세요.")
    recover(data, now)
    require(data["fp"] >= q["fpCost"], rule_codes.INSUFFICIENT_FP, "대체 사냥에 필요한 FP가 부족합니다.")
    _, _, version, drops, policy = release()
    level = data["skills"].get(policy["skillId"], 0)
    context = dict(id=rid, drops=adjusted(drops[species], species, level),
                   units=[dict(id=f"substitute:{i}", side="enemy", hp=0) for i in range(q["enemyCount"])])
    materials = loot(context, game_states.BATTLE_WIN)["materials"]
    data["fp"] -= q["fpCost"]
    data["lastUserActivityAt"] = now
    stock = data.setdefault("materials", {})
    for item in materials:
        name = item["materialId"]
        stock[name] = stock.get(name, 0) + item["quantity"]
    return dict(substituteHunt=dict(q, dropCatalogVersion=version, dissectionPolicyVersion=policy["version"],
                materials=materials, fpConsumed=q["fpCost"], fpRemaining=data["fp"], playerVersion=data["version"]+1))
