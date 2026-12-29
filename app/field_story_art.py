"""발행한 장면 삽화만 해시가 고정된 목록으로 읽는다. 원고와 플레이 기록은 변경하지 않는다."""
from functools import lru_cache
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import yaml

from app import character_story, story_fields
from app.story_release import read_image, story_root, unique_object

LOCK = story_fields.ROOT.parent / "field-story-art.lock.json"
CATALOG = "ledger/catalog/story-*.yaml"
PREFIX = "image.backend.story."
ART_ROOT = "assets/story/illustrations"
MAIN = "main"
ASSETS, BINDINGS = "assets", "bindings"
STORY, SCENE = "story", "scene"
SOURCE, VERSION, IDENTIFIER = "source", "version", "managementId"
PATH, DIGEST = "path", "sha256"
REGISTRATIONS = "registrations"
RETIRED = "retired"
LIFECYCLE = "lifecycle_status"
ART_URL = "/v1/game/story/illustrations/{}?sha256={}"
STORY_BOOK = "{}-story.json"
SAFE_KEY = re.compile(r"[a-z0-9][a-z0-9._-]*")
HASH = re.compile(r"[a-f0-9]{64}")


def build_lock(root, books):
    """스토리별 발행 장면과 등록을 대조한다. 누락·중복·경로 이탈 시 이전 잠금을 유지한다."""
    assets, bindings = {}, {}
    for path in sorted(root.glob(CATALOG)):
        catalog = yaml.load(path.read_bytes(), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
        for row in catalog[REGISTRATIONS]:
            source = row[SOURCE]
            name = source.get(STORY)
            scene = source.get(SCENE)
            if name not in books or not scene or row[VERSION] != MAIN or source.get(LIFECYCLE) == RETIRED:
                continue
            key = Path(row[PATH]).stem
            folder = Path(ART_ROOT) / name
            file = Path(row[PATH])
            if (not SAFE_KEY.fullmatch(key) or not SAFE_KEY.fullmatch(name)
                    or not file.is_relative_to(folder) or ".." in file.parts
                    or key != f"{row[IDENTIFIER].removeprefix(PREFIX)}-{MAIN}"
                    or not row[IDENTIFIER].startswith(PREFIX) or file.suffix != ".webp"
                    or not HASH.fullmatch(row[DIGEST])):
                raise ValueError(f"삽화 등록 경로 오류 {key}")
            scenes = bindings.setdefault(name, {})
            if scene not in books[name][character_story.SCENES] or scene in scenes or key in assets:
                raise ValueError(f"장면 삽화 연결 오류 {name} {scene}")
            assets[key] = {PATH: row[PATH], DIGEST: row[DIGEST]}
            read_image({ASSETS: assets}, key, root)
            scenes[scene] = key
    return {ASSETS: assets, BINDINGS: bindings}


def publish():
    books = {name: json.loads((LOCK.parent / STORY_BOOK.format(name)).read_bytes())
             for name in story_fields.packs()}
    doc = build_lock(story_root(), books)
    if not doc[ASSETS]:
        raise ValueError("등록된 필드 삽화가 없습니다.")
    with NamedTemporaryFile(dir=LOCK.parent, delete=False) as output:
        output.write(json.dumps(doc, ensure_ascii=False, indent=2).encode())
    Path(output.name).replace(LOCK)
    print(f"장면 삽화 {len(doc[ASSETS])}건 연결")


@lru_cache(maxsize=2)
def _read(path, modified, inode):
    return json.loads(path.read_bytes(), object_pairs_hook=unique_object)


def current():
    try:
        stat = LOCK.stat()
        return _read(LOCK, stat.st_mtime_ns, stat.st_ino)
    except FileNotFoundError:
        return {ASSETS: {}, BINDINGS: {}}


def illustration(name, scene, title):
    doc = current()
    key = doc[BINDINGS].get(name, {}).get(scene)
    if key:
        return dict(url=ART_URL.format(key, doc[ASSETS][key][DIGEST]), alt=title)


if __name__ == "__main__":
    publish()
