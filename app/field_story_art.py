"""발행한 장면 삽화만 해시가 고정된 목록으로 읽는다. 원고와 플레이 기록은 변경하지 않는다."""
from functools import lru_cache
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import yaml

from app import character_story, story_fields, story_frames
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
    palettes = {}
    for name, book in books.items():
        for scene, definition in book[character_story.SCENES].items():
            if story_frames.FRAMES in definition:
                frames = definition[story_frames.FRAMES]
                if not frames or any(not frame[story_frames.ALT].strip() for frame in frames.values()):
                    raise ValueError(f"빈 장면 또는 대체문 {name} {scene}")
                palettes[name, scene] = {frame[story_frames.ART] for frame in frames.values()}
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
            palette = palettes.get((name, scene))
            if scene not in books[name][character_story.SCENES] or key in assets:
                raise ValueError(f"장면 삽화 연결 오류 {name} {scene}")
            if palette is None and scene in scenes:
                raise ValueError(f"단일 삽화 장면에 중복 등록 {name} {scene}")
            if palette is not None and key not in palette:
                raise ValueError(f"장면에 지정되지 않은 삽화 {name} {scene} {key}")
            assets[key] = {PATH: row[PATH], DIGEST: row[DIGEST]}
            read_image({ASSETS: assets}, key, root)
            if palette is not None:
                scenes.setdefault(scene, []).append(key)
            else:
                scenes[scene] = key
    for (name, scene), expected in palettes.items():
        if set(bindings.get(name, {}).get(scene, ())) != expected:
            raise ValueError(f"필수 삽화 등록 누락 {name} {scene}")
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


def ready(name, book):
    """장면 전체의 그림이 필요한 대본만 잠금과 대조한다. 한 컷 방식은 삽화를 생략할 수 있다."""
    chapters = book[character_story.SCENES]
    if not any(story_frames.FRAMES in scene for scene in chapters.values()):
        return True
    doc = current()
    scenes = doc[BINDINGS].get(name, {})
    for scene, definition in chapters.items():
        if story_frames.FRAMES not in definition:
            continue
        frames = definition[story_frames.FRAMES]
        expected = {frame[story_frames.ART] for frame in frames.values()}
        if definition[story_frames.ENTRY] not in frames or not isinstance(scenes.get(scene), list):
            return False
        if set(scenes[scene]) != expected or not expected <= doc[ASSETS].keys():
            return False
    return True


def illustration(name, scene, title, frame_art=None):
    doc = current()
    key = doc[BINDINGS].get(name, {}).get(scene)
    if frame_art is not None:
        if not isinstance(key, list) or frame_art not in key:
            raise ValueError(f"등록되지 않은 장면 삽화 {name} {scene}")
        key = frame_art
    if isinstance(key, str) and key:
        return dict(url=ART_URL.format(key, doc[ASSETS][key][DIGEST]), alt=title)


if __name__ == "__main__":
    publish()
