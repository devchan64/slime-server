"""공개 실행본과 소비자 잠금을 읽는다. 에셋 원본 검사는 명시적으로 실행한다."""
import argparse
from app import story_codes as codes
from functools import lru_cache
import os
import yaml
from hashlib import sha256
import json
from pathlib import Path
import re

from app.map_asset_source import (MAP_ASSET_LOCK_PATH, open_verified_map_read_snapshot,
                                  parse_map_asset_lock_bytes, read_map_asset_lock_bytes,
                                  read_verified_map_source_document, validate_map_asset_sources)
from app.story_engine import compile_story_scene
from app.story_engine.pictures import referenced_pictures

PORTRAIT_VERSION = "v1"
SERVER_ROOT = Path(__file__).resolve().parents[1]
STORY_PATH = "ledger/story/garam-main.json"
RELEASE = SERVER_ROOT / STORY_PATH


def unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"중복 실행 데이터 키 {key}")
        result[key] = value
    return result


def map_ids(data):
    if isinstance(data, dict):
        if "mapId" in data:
            yield data["mapId"]
        for value in data.values():
            yield from map_ids(value)
    elif isinstance(data, list):
        for value in data:
            yield from map_ids(value)


def load_release(path=RELEASE):
    doc = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
    scenes = doc["scenes"]
    end = doc["releaseEnd"]
    last = end["sceneId"]
    if last not in scenes or len(scenes[last]["saveSlots"]) != end["beatIndex"] + 1:
        raise ValueError("공개 종료 단계 불일치")
    maps = parse_map_asset_lock_bytes(read_map_asset_lock_bytes(MAP_ASSET_LOCK_PATH))
    for name in set(map_ids(scenes)):
        if f"assets/maps/map_names/{name}.yaml" not in maps:
            raise ValueError(f"맵 잠금 누락 {name}")
    graphs = {}
    used = set()
    current = "opening"
    while current is not None:
        if current not in scenes or current in graphs:
            raise ValueError(f"잘못된 장면 연결 {current}")
        scene = scenes[current]
        graph = compile_story_scene(scene["script"])
        if graph.header["sceneId"] != current or graph.header["storyId"] != doc["storyId"]:
            raise ValueError("장면 식별자 불일치")
        graphs[current] = graph
        pictures = scene.get("pictures", {})
        bindings = scene.get("bindings", {})
        keys = referenced_pictures(bindings)
        if keys != set(pictures):
            raise ValueError(f"화면 삽화 연결 불일치 {current}")
        used.update(pic["asset"] for pic in pictures.values())
        used.update(step["asset"] for step in graph.steps.values() if step["op"] == codes.SHOW)
        exits = {step["nextScene"] for step in graph.steps.values() if step["op"] == codes.COMPLETE}
        if len(exits) != 1 or (current == last) != (None in exits):
            raise ValueError(f"공개 장면 경계 오류 {current}")
        current = exits.pop()
    if set(graphs) != set(scenes) or used != set(doc["assets"]):
        raise ValueError("연결되지 않은 장면 또는 삽화 잠금 불일치")
    for record in doc["assets"].values():
        path = Path(record["path"])
        if (path.parts[:3] != ("assets", "story", "illustrations") or ".." in path.parts
                or path.suffix != ".webp" or not re.fullmatch("[0-9a-f]{64}", record["sha256"])):
            raise ValueError("삽화 잠금 형식 오류")
    return doc, graphs


def read_image(doc, asset_id, root):
    record = doc["assets"][asset_id]
    path = Path(root).resolve()
    for part in Path(record["path"]).parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("삽화 링크는 허용하지 않습니다.")
    data = path.read_bytes()
    if sha256(data).hexdigest() != record["sha256"]:
        raise ValueError(f"삽화 해시 불일치 {asset_id}")
    return data


# 공개 대사에 등장하는 화자만 허용한다. 실제 경로와 버전은 에셋 등록부에서 확인한다.
SPEAKERS = {
    "주인공": "garam", "카일": "doyun", "유나": "yuna", "리네": "harin",
    "모라": "mora", "라온": "raon", "다온": "daon", "서린": "seorin",
    "미레": "mire", "브루노": "mugyeom", "로엔": "roen", "세르크": "serk",
    "다미": "dami", "이든": "eden", "포로1": "prisoner",
    "시루": "siru", "마엘": "mael", "토빈": "damho", "세온": "seon", "테사": "tesa",
    "바르덴": "barden", "드렌": "dren", "에드란": "edran", "키란": "eungyeol",
    "볼커": "goram", "하제": "haje", "이레크": "irek", "이솔": "isol",
    "베라": "jiseo", "줄리안": "jiwan", "나린": "narin", "오르센": "orsen",
    "로미": "romi", "사벨": "sabel", "니카": "suan", "샛별": "yeonsu",
}


def story_root():
    return Path(os.environ.get("SLIME_STORY_ASSET_ROOT") or Path(__file__).resolve().parents[2] / "slime-assets")


@lru_cache(maxsize=4)
def portraits(root):
    allowed = {f"assets/story/portraits/{name}-face-v1.webp" for name in SPEAKERS.values()}
    records = {}
    for group in ("a-c", "d-g", "h-l", "m", "n-p", "q-r", "s", "t-z"):
        path = root / "ledger/catalog" / f"story-{group}.yaml"
        if not path.is_file():
            continue
        for item in yaml.load(path.read_bytes(), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))["registrations"]:
            if item["path"] not in allowed:
                continue
            key = Path(item["path"]).stem
            if key in records or item["version"] != PORTRAIT_VERSION or not re.fullmatch("[0-9a-f]{64}", item["sha256"]):
                raise ValueError(f"초상화 등록 오류 {key}")
            records[key] = {"path": item["path"], "sha256": item["sha256"]}
    return records


def verify_assets(doc, root):
    faces = portraits(root)
    if len(faces) != len(SPEAKERS):
        raise ValueError("가람편 초상화 등록 누락")
    for key in faces:
        read_image({"assets": faces}, key, root)
    source = root / "assets/maps"
    with open_verified_map_read_snapshot():
        files = validate_map_asset_sources(source)
        for name in set(map_ids(doc["scenes"])):
            read_verified_map_source_document(f"map_names/{name}.yaml", source)
    for asset in doc["assets"]:
        read_image(doc, asset, root)
    return len(files)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--assets", type=Path)
    args = parser.parse_args()
    release, graphs = load_release()
    print(f"오프닝 포함 장면 {len(graphs)}개, 삽화 참조 {len(release['assets'])}개")
    if args.assets:
        print(f"맵 {verify_assets(release, args.assets)}개와 삽화 원본 검증 완료")
