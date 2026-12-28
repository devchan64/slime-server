"""신규 도시·야외 필드와 그곳의 신규 종만 묶어 편집 후보를 만든다."""
from dataclasses import dataclass
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import yaml

from app.config_documents import UniqueMappingYamlLoader, read_managed_yaml_document
from app.content_release import approved_ledger
from app.monster_registration import (
    APPROVAL_PATH, DATA, DIFFICULTY, DISSECTION_POLICY, DOCUMENT_PATTERN, DROP_DIRECTORY,
    DROP_INDEX, DROPS, ENCOUNTER_ID, ENCOUNTER_INDEX, ENCOUNTERS, ENTRY_DIRECTORY, INCLUDES,
    LEDGER_DIRECTORY, MONSTERS, PROFILES, SKILL_INDEX, SPAWN_INDEX, SPECIES_DIRECTORY,
    SPECIES_ID, SPECIES_INDEX, VERSION,
)

CITY_INDEX = "ledger/cities/index.yaml"
CITY_MAP_INDEX = "city_layouts/index.yaml"
FIELD_MAP_INDEX = "field_waypoints/index.yaml"
LAYOUTS = "layouts"
CITIES = "cities"
FACILITIES = "facilities"
CITY_ID = "cityId"
MAPS = "maps"
IDENTIFIER = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")


@dataclass(frozen=True)
class RegionAdditions:
    cities: frozenset[str]
    fields: frozenset[str]
    species: frozenset[str]


def require_additions(before: dict, after: dict, expected: frozenset[str]) -> None:
    """기존 항목의 삭제·교체와 요청에 없는 키 추가를 모두 거절한다."""
    if after.keys() - before.keys() != expected or after | before != after:
        raise ValueError("기존 원장 변경 또는 요청 범위 밖 추가입니다.")


def prepare_region_documents(files: dict[str, bytes], candidate: Path, scope: RegionAdditions) -> dict[str, bytes]:
    """발행 ZIP에 변경분만 겹쳐 검사한다. 입력과 편집 DB에는 쓰지 않는다."""
    if scope.cities & scope.fields or not scope.fields:
        raise ValueError("신규 필드와 도시 ID를 확인하세요.")
    approved = json.loads(files[APPROVAL_PATH])
    changes = {}
    allowed = set()

    def document(name: str):
        path = candidate / name
        if path.resolve() != candidate.resolve() / name:
            raise ValueError("편집 후보에 링크를 사용할 수 없습니다.")
        identifier, data = read_managed_yaml_document(path)
        if approved.setdefault(name, identifier) != identifier:
            raise ValueError(f"관리 ID 변경 {name}")
        allowed.add(name)
        body = path.read_bytes()
        if files.get(name) != body:
            changes[name] = body
        return data

    def original(name: str):
        return yaml.load(files[name], Loader=UniqueMappingYamlLoader)[DATA]

    def index(name: str, groups: dict):
        before = original(name)
        after = document(name)
        if name == SPAWN_INDEX:
            before[VERSION] += 1
        if before | {INCLUDES: after[INCLUDES]} != after or before[INCLUDES].keys() != after[INCLUDES].keys():
            raise ValueError(f"색인 범위 또는 버전 오류 {name}")
        for group, entries in before[INCLUDES].items():
            updated = after[INCLUDES][group]
            if group not in groups:
                require_additions(entries, updated, frozenset())
                continue
            keys, folder = groups[group]
            if keys is None:
                keys = updated.keys() - entries.keys()
            require_additions(entries, updated, keys)
            for key in keys:
                if not IDENTIFIER.fullmatch(key) or updated[key] != f"{folder}/{key}.yaml":
                    raise ValueError(f"등록 경로 오류 {key}")
                child = (Path(name).parent / updated[key]).as_posix()
                if child in files:
                    raise ValueError(f"이미 등록된 문서 {child}")
                data = document(child)
                if group == FACILITIES and data[CITY_ID] not in scope.cities:
                    raise ValueError("신규 시설은 신규 도시에서만 등록할 수 있습니다.")
                if group == ENCOUNTERS and data[SPECIES_ID] != key:
                    raise ValueError("신규 조우의 종이 일치하지 않습니다.")
                if group == MAPS:
                    placed.update(row[ENCOUNTER_ID] for row in data)

    placed = set()
    index(CITY_INDEX, {CITIES: (scope.cities, CITIES), FACILITIES: (None, FACILITIES)})
    index(SPAWN_INDEX, {MAPS: (scope.fields, MAPS)})
    index(SPECIES_INDEX, {MONSTERS: (scope.species, SPECIES_DIRECTORY)})
    index(ENCOUNTER_INDEX, {ENCOUNTERS: (scope.species, ENTRY_DIRECTORY)})
    index(DROP_INDEX, {DROPS: (scope.species, DROP_DIRECTORY)})
    if not scope.species <= placed or not placed <= original(ENCOUNTER_INDEX)[INCLUDES][ENCOUNTERS].keys() | scope.species:
        raise ValueError("필드 배치와 조우가 일치하지 않습니다.")
    for name, group in ((SKILL_INDEX, PROFILES), (DISSECTION_POLICY, DIFFICULTY)):
        before, after = original(name), document(name)
        if before | {group: after[group]} != after:
            raise ValueError(f"기존 정책 변경 {name}")
        require_additions(before[group], after[group], scope.species)
    for path in (candidate / LEDGER_DIRECTORY).rglob(DOCUMENT_PATTERN):
        name = path.relative_to(candidate).as_posix()
        if path.is_symlink() or (name not in allowed and files.get(name) != path.read_bytes()):
            raise ValueError(f"대상 밖 문서 {name}")
    changes[APPROVAL_PATH] = (json.dumps(approved, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
    with TemporaryDirectory() as directory:
        root = Path(directory)
        merged = files | changes
        for name in [*approved, APPROVAL_PATH]:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(merged[name])
        approved_ledger(root)
    return changes


def prepare_region_release(files: dict[str, bytes], candidate: Path, scope: RegionAdditions,
                           map_root: Path, map_lock: Path) -> dict[str, bytes]:
    """소비자 잠금의 파일 검증과 도시·필드 집합 대조를 마친 뒤에만 등록 묶음을 반환한다."""
    from app.map_asset_source import MAP_ASSET_LOCK_PATH, validate_map_asset_sources

    lock_bytes = map_lock.read_bytes()
    validate_map_asset_sources(map_root, map_lock)
    changes = prepare_region_documents(files, candidate, scope)
    combined = files | changes
    for index, group, source, category in (
        (CITY_INDEX, CITIES, CITY_MAP_INDEX, LAYOUTS),
        (SPAWN_INDEX, MAPS, FIELD_MAP_INDEX, MAPS),
    ):
        expected = yaml.load(combined[index], Loader=UniqueMappingYamlLoader)[DATA][INCLUDES][group]
        actual = read_managed_yaml_document(map_root / source)[1][INCLUDES][category]
        if expected.keys() != actual.keys():
            raise ValueError(f"맵과 등록 대상 불일치 {source}")
    if map_lock.read_bytes() != lock_bytes:
        raise ValueError("등록 검증 중 맵 잠금 변경")
    changes[MAP_ASSET_LOCK_PATH.name] = lock_bytes
    return changes
