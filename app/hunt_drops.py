"""일반 전투와 대리 사냥이 공유하는 드롭 보정 규칙."""

from functools import lru_cache

import yaml

from app.content_release import collect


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


def adjusted(drop, species, level):
    policy = release()[4]
    difficulty = policy["difficultyBySpecies"][species]
    values = policy["efficiencyBasisPointsByDifficulty"][str(difficulty)]
    rate = values[min(level, len(values) - 1)]
    return dict(
        drop,
        materials=[
            dict(item, chanceBasisPoints=item["chanceBasisPoints"] * rate // 10000)
            for item in drop["materials"]
        ],
    )
