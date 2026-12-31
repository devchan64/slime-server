"""발행한 장면 삽화만 해시가 고정된 목록으로 읽는다. 원고와 플레이 기록은 변경하지 않는다."""
from functools import lru_cache
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import yaml

from app import character_story, story_fields, story_frames
from app.domain import story_regions
from app.story_engine.pictures import CUES, START_LINE
from app.story_engine.pictures import HOLD_PICTURE, PICTURE, TEXT_ONLY, apply_picture, stage_display, stage_picture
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


def validate_bound_picture(bound, key, alt):
    """명시한 그림이 다른 장면이나 작품의 등록을 참조하지 못하게 한다."""
    if not isinstance(key, str) or not key or not isinstance(alt, str) or not alt.strip():
        raise ValueError("삽화 ID와 대체문을 확인하세요.")
    allowed = bound if isinstance(bound, list) else (bound,)
    if key not in allowed:
        raise ValueError("삽화가 현재 장면에 등록되지 않았습니다.")


def validate_line_bindings(books, bindings):
    """잠금을 교체하기 전에 분기 전용 발화와 프레임까지 확인한다."""
    for name, book in books.items():
        for scene, definition in book[character_story.SCENES].items():
            bound = bindings.get(name, {}).get(scene)
            directive = definition.get(PICTURE)
            if directive not in (None, TEXT_ONLY, HOLD_PICTURE):
                validate_bound_picture(bound, directive, definition.get(story_frames.ALT))
            groups = [definition.get(character_story.LINES, ()), *definition.get(character_story.VARIANTS, ())]
            groups.extend(frame[story_frames.LINES] for frame in definition.get(story_frames.FRAMES, {}).values())
            for lines in groups:
                for line in lines:
                    key = line.get(PICTURE)
                    if key is not None and key != TEXT_ONLY:
                        validate_bound_picture(bound, key, line.get(story_frames.ALT))


def build_lock(root, books):
    """스토리별 발행 장면과 등록을 대조한다. 누락·중복·경로 이탈 시 이전 잠금을 유지한다."""
    assets, bindings = {}, {}
    palettes = {}
    for name, book in books.items():
        for scene, definition in book[character_story.SCENES].items():
            if CUES in definition:
                cues = definition[CUES]
                if not cues or story_frames.FRAMES in definition:
                    raise ValueError(f"삽화 공개 방식 오류 {name} {scene}")
                for cue in cues:
                    if not cue[story_frames.ALT].strip() or not 1 <= cue[START_LINE] <= len(definition[story_frames.LINES]):
                        raise ValueError(f"삽화 공개 위치 오류 {name} {scene}")
                palettes[name, scene] = {cue[PICTURE] for cue in cues}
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
    validate_line_bindings(books, bindings)
    return {ASSETS: assets, BINDINGS: bindings}


def publish():
    books = {name: json.loads((LOCK.parent / STORY_BOOK.format(name)).read_bytes())
             for name in story_fields.packs()}
    # 트레이스 원고는 장면 ID가 최상위 키다. 공개 샘플에는 이 파일이 없어도 된다.
    trace = LOCK.parent / STORY_BOOK.format(story_regions.TRACE)
    if trace.is_file():
        books[story_regions.TRACE] = {character_story.SCENES: json.loads(trace.read_bytes())}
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


def bound_illustration(name, scene, key, alt):
    """명시적 그림은 현재 장면의 잠금과 대체문이 모두 필요하다."""
    doc = current()
    validate_bound_picture(doc[BINDINGS].get(name, {}).get(scene), key, alt)
    return dict(url=ART_URL.format(key, doc[ASSETS][key][DIGEST]), alt=alt)


def line_display(name, scene, line, result):
    """공용 발화 응답에 명시된 그림만 추가한다. 기본 그림은 재생기가 상속한다."""
    directive = line.get(PICTURE)
    image = None
    if directive is not None and directive != TEXT_ONLY:
        image = bound_illustration(name, scene, directive, line.get(story_frames.ALT))
    return apply_picture(result, directive, image)


def held_display(name, scenes, progress, *, automatic):
    """저장 근거가 없을 때는 합류점이나 다른 경로의 그림을 대신 노출하지 않는다."""
    source = stage_picture(HOLD_PICTURE, progress)
    hidden = stage_display(TEXT_ONLY, None)
    if not isinstance(source, dict):
        return hidden
    scene_id = source.get(SCENE)
    scene = scenes.get(scene_id)
    if not scene or scene.get(PICTURE) in (TEXT_ONLY, HOLD_PICTURE):
        return hidden
    if story_frames.FRAMES in scene:
        frame = scene[story_frames.FRAMES].get(source.get(story_frames.FRAME))
        if not frame or frame.get(PICTURE) in (TEXT_ONLY, HOLD_PICTURE):
            return hidden
        image = illustration(name, scene_id, frame[story_frames.ALT], frame[story_frames.ART])
        return stage_display(None, image) or hidden
    return single_display(name, scene_id, scene, automatic=automatic) or hidden


def single_display(name, scene_id, scene, *, automatic):
    """명시적 연결이 없을 때만 기존 장면별 자동 조회를 허용한다."""
    directive = scene.get(PICTURE)
    image = None
    if directive is None and automatic:
        image = illustration(name, scene_id, scene[character_story.TITLE])
    elif directive not in (None, TEXT_ONLY):
        image = bound_illustration(name, scene_id, directive, scene.get(story_frames.ALT))
    return stage_display(directive, image)


def scene_display(name, scenes, scene_id, progress, *, automatic, frame=None):
    """단일 삽화 장면의 이전 경로는 저장된 장면 참조로만 복원한다."""
    scene = scenes[scene_id]
    directive = (frame if frame is not None else scene).get(PICTURE)
    if directive == HOLD_PICTURE:
        return held_display(name, scenes, progress, automatic=automatic)
    if directive == TEXT_ONLY:
        return stage_display(directive, None)
    return single_display(name, scene_id, scene, automatic=automatic)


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
