"""신규 종의 등록 후보를 격리된 원장에서 검사하고 편집 서비스용 변경 묶음을 만든다."""
import argparse
from hashlib import sha256
import json
import yaml
from pathlib import Path
from tempfile import TemporaryDirectory

from app.domain.spawn_count import COUNT, PLACEMENT, PLACEMENT_RANDOM, PLACEMENT_TYPE
from app.config_documents import UniqueMappingYamlLoader, read_managed_yaml_document
from app.content_release import approved_ledger, collect, fingerprint

MANAGEMENT_ID = "managementId"
APPROVAL_PATH = "deploy/game-ledger.json"
LEDGER_DIRECTORY = "ledger"
DOCUMENT_PATTERN = "*.yaml"
SPECIES_INDEX = "ledger/monsters/index.yaml"
ENCOUNTER_INDEX = "ledger/monster_encounters/index.yaml"
DROP_INDEX = "ledger/monsters/drops.yaml"
MATERIAL_INDEX = "ledger/items/materials/index.yaml"
SKILL_INDEX = "ledger/monsters/skills.yaml"
DISSECTION_POLICY = "ledger/monsters/dissection.yaml"
GUILD_PRICES = "ledger/economy/guild-material-prices.yaml"
ACHIEVEMENTS = ("ledger/achievements/index.yaml", "ledger/achievements/species-hunts.yaml")
SPAWN_INDEX = "ledger/monster_spawns/index.yaml"
VERSION = "version"
SPAWN_ID = "id"
SPAWN_DIRECTORY = "ledger/monster_spawns/maps"
INCLUDES = "includes"
MONSTERS = "monsters"
ENCOUNTERS = "encounters"
DROPS = "species"
MATERIALS = "materials"
MATERIAL_ID = "materialId"
SPECIES_ID = "speciesId"
ENCOUNTER_ID = "encounterId"


ENTRY_DIRECTORY = "entries"
SPECIES_DIRECTORY = "species"
DROP_DIRECTORY = "drop_species"
DATA = "data"
PROFILES = "profiles"
DIFFICULTY = "difficultyBySpecies"
PRICES = "prices"
HUNT_GROUP = "achievements"


def validate_additions(before, after, keys: tuple[str, ...], allowed: set[str]):
    """허용한 키만 추가하고 기존 항목, 버전, 다른 분류가 그대로인지 확인한다."""
    if keys:
        key = keys[0]
        if {**after, key: before[key]} != before:
            raise ValueError("등록 대상 외 분류 변경")
        validate_additions(before[key], after[key], keys[1:], allowed)
    elif not set(after).difference(before) <= allowed or after | before != after:
        raise ValueError("기존 항목 변경 또는 등록 범위 밖 추가")


def validate_spawn_registration(original: list, proposed: list, species: str) -> bool:
    """종 추가만 하면 False, 기존 무작위 심볼 하나를 새 종에 배분하면 True를 반환한다."""
    if len(proposed) != len(original) + 1 or proposed[-1][ENCOUNTER_ID] != species:
        raise ValueError("신규 종의 배치 하나만 추가할 수 있습니다.")
    changed = [(old, new) for old, new in zip(original, proposed) if old != new]
    if not changed:
        return False
    if len(changed) != 1:
        raise ValueError("한 배치에서만 심볼을 나눌 수 있습니다.")
    old, new = changed[0]
    placement = old[PLACEMENT]
    count = placement.get(COUNT)
    if placement[PLACEMENT_TYPE] != PLACEMENT_RANDOM or type(count) is not int or count < 2:
        raise ValueError("무작위 배치에 기존 심볼이 하나 이상 남아야 합니다.")
    if type(new[PLACEMENT].get(COUNT)) is not int or new != old | {PLACEMENT: placement | {COUNT: count - 1}}:
        raise ValueError("기존 배치는 심볼 한 개만 줄일 수 있습니다.")
    added = proposed[-1]
    if not added.get(SPAWN_ID) or any(row[SPAWN_ID] == added[SPAWN_ID] for row in original):
        raise ValueError("새 배치 ID가 필요합니다.")
    expected = old | {SPAWN_ID: added[SPAWN_ID], ENCOUNTER_ID: species, PLACEMENT: placement | {COUNT: 1}}
    if type(added[PLACEMENT].get(COUNT)) is not int or added != expected:
        raise ValueError("신규 심볼은 기존 배치와 같은 위치와 조건을 사용해야 합니다.")
    return True


def registration_paths(root: Path, species: str, field: str) -> set[str]:
    """경로는 종과 실제 드롭 재료에서 도출한다. 기존 종과 다른 맵은 변경 대상에서 제외한다."""
    def data(name):
        path = root / name
        if path.resolve() != root.resolve() / name:
            raise ValueError("원장 링크를 사용할 수 없습니다.")
        return read_managed_yaml_document(path)[1]

    def included(index, group, key, folder):
        if not key or not all(part.isascii() and part.isalnum() for part in key.split("-")):
            raise ValueError("등록 키를 확인하세요.")
        relative = data(index)[INCLUDES][group][key]
        if relative != f"{folder}/{key}.yaml":
            raise ValueError(f"등록 경로 불일치 {key}")
        return str(Path(index).parent / relative)

    if not all(value and all(part.isascii() and part.isalnum() for part in value.split("-"))
               for value in (species, field)):
        raise ValueError("종과 필드 ID를 확인하세요.")
    spawn = f"{SPAWN_DIRECTORY}/{field}.yaml"
    encounter = included(ENCOUNTER_INDEX, ENCOUNTERS, species, ENTRY_DIRECTORY)
    drop = included(DROP_INDEX, DROPS, species, DROP_DIRECTORY)
    if data(encounter)[SPECIES_ID] != species or not any(row[ENCOUNTER_ID] == species for row in data(spawn)):
        raise ValueError("조우와 필드 연결을 확인하세요.")
    paths = {SPECIES_INDEX, ENCOUNTER_INDEX, DROP_INDEX, MATERIAL_INDEX, SKILL_INDEX,
             DISSECTION_POLICY, GUILD_PRICES, *ACHIEVEMENTS, SPAWN_INDEX, spawn, encounter, drop,
             included(SPECIES_INDEX, MONSTERS, species, SPECIES_DIRECTORY)}
    for item in data(drop)[MATERIALS]:
        paths.add(included(MATERIAL_INDEX, MATERIALS, item[MATERIAL_ID], ENTRY_DIRECTORY))
    for suffix in ("", "-10", "-100"):
        paths.add(f"ledger/achievements/general/general-hunt-{species}{suffix}.yaml")
    return paths


def prepare_registration(files: dict[str, bytes], candidate: Path, species: str, field: str) -> dict[str, bytes]:
    """후보가 기존 문서를 삭제하거나 관리 ID를 교체하면 발행 전에 거절한다."""
    allowed = registration_paths(candidate, species, field)
    approved = json.loads(files[APPROVAL_PATH])
    if f"ledger/monsters/species/{species}.yaml" in approved:
        raise ValueError("이미 등록된 종입니다.")
    material_ids = {Path(name).stem for name in allowed if Path(name).parent == Path(MATERIAL_INDEX).parent / ENTRY_DIRECTORY}
    hunt_ids = {f"general-hunt-{species}{suffix}" for suffix in ("", "-10", "-100")}
    groups = {
        SPECIES_INDEX: ((INCLUDES, MONSTERS), {species}),
        ENCOUNTER_INDEX: ((INCLUDES, ENCOUNTERS), {species}),
        DROP_INDEX: ((INCLUDES, DROPS), {species}),
        SKILL_INDEX: ((PROFILES,), {species}),
        DISSECTION_POLICY: ((DIFFICULTY,), {species}),
        MATERIAL_INDEX: ((INCLUDES, MATERIALS), material_ids),
        GUILD_PRICES: ((PRICES,), material_ids),
        **{name: ((INCLUDES, HUNT_GROUP), hunt_ids) for name in ACHIEVEMENTS},
    }
    changes = {}
    split_spawn = False
    for path in (candidate / LEDGER_DIRECTORY).rglob(DOCUMENT_PATTERN):
        name = path.relative_to(candidate).as_posix()
        if path.is_symlink() or not path.resolve().is_relative_to(candidate.resolve()):
            raise ValueError("원장 링크를 사용할 수 없습니다.")
        body = path.read_bytes()
        if files.get(name) == body:
            continue
        if name not in allowed:
            raise ValueError(f"등록 범위 밖 변경 {name}")
        identifier, data = read_managed_yaml_document(path)
        if name in approved:
            original = yaml.load(files[name], Loader=UniqueMappingYamlLoader)[DATA]
            if name in groups:
                validate_additions(original, data, *groups[name])
            elif name == f"{SPAWN_DIRECTORY}/{field}.yaml":
                split_spawn = validate_spawn_registration(original, data, species)
            elif name == SPAWN_INDEX:
                if type(data.get(VERSION)) is not int or data != original | {VERSION: original[VERSION] + 1}:
                    raise ValueError("배치 색인은 버전만 한 단계 올릴 수 있습니다.")
            else:
                raise ValueError("기존 개별 문서 변경")
        if approved.setdefault(name, identifier) != identifier:
            raise ValueError(f"기존 관리 ID 변경 {name}")
        changes[name] = body
    if split_spawn != (SPAWN_INDEX in changes):
        raise ValueError("기존 배치를 나눌 때만 배치 버전을 한 단계 올려야 합니다.")
    return validated_package(files, changes)


def validated_package(files: dict[str, bytes], changes: dict[str, bytes]) -> dict[str, bytes]:
    """등록과 일괄 편집 모두 관리 ID를 보존하고 격리된 발행본 전체를 검사한다."""
    approved = json.loads(files[APPROVAL_PATH])
    changes = changes.copy()
    for name, body in changes.items():
        path = Path(name)
        if path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] != LEDGER_DIRECTORY:
            raise ValueError("원장 경로가 아닙니다.")
        identifier = yaml.load(body, Loader=UniqueMappingYamlLoader)[MANAGEMENT_ID]
        if approved.setdefault(name, identifier) != identifier:
            raise ValueError(f"기존 관리 ID 변경 {name}")
    changes[APPROVAL_PATH] = (json.dumps(approved, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
    with TemporaryDirectory() as directory:
        root = Path(directory)
        merged = files | changes
        for name in [*approved, APPROVAL_PATH]:
            destination = root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(merged[name])
        approved_ledger(root)
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("species")
    parser.add_argument("field")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    files = collect()
    changes = prepare_registration(files, args.candidate, args.species, args.field)
    args.output.mkdir(exist_ok=False)
    for name, body in changes.items():
        destination = args.output / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(body)
    print(json.dumps(dict(baseline=fingerprint(files), target=fingerprint(files | changes),
                          changes={name: sha256(body).hexdigest() for name, body in changes.items()})))


if __name__ == "__main__":
    main()
