"""전용 지역 등록 자료를 읽고 스토리별 지도 접근과 장면 전장 연결을 확인한다."""
from functools import lru_cache
import json
from pathlib import Path

from app.domain import story_regions
from app.domain.encounter_arenas import FIELD_ARENAS

ROOT = Path(__file__).resolve().parents[1] / ".local" / "story-fields"
FIELDS, STORY, PLACES = "fields", "story", "places"
NAMES = "names"
SCENE_ARENAS = "sceneArenas"
STORY_LAYOUTS = "storyBattlefields"
PACK_PATTERN = "*.json"


@lru_cache(maxsize=1)
def packs():
    result = {}
    seen = set()
    for path in sorted(ROOT.glob(PACK_PATTERN)):
        book = json.loads(path.read_bytes())
        if book[STORY] != path.stem or seen.intersection(book[FIELDS]) or not book[PLACES]:
            raise ValueError(f"전용 지역 등록 충돌 {path.name}")
        seen.update(book[FIELDS])
        result[path.stem] = book
    return result


def owner(name: str) -> str | None:
    return next((key for key, pack in packs().items() if name in pack[FIELDS]), None)


def belongs_to_story(data, map_id) -> bool:
    return story_regions.belongs_to_story(data, map_id, dedicated_story=owner(map_id))


def bind_scene_arenas(field, spec, fields):
    """전용 지형은 해당 필드의 고정 전투에만 허용한다. 공용 전장 ID는 덮어쓰지 않는다."""
    bindings = spec.get(SCENE_ARENAS, {})
    layouts = spec.get(STORY_LAYOUTS, {})
    if not bindings and not layouts:
        return
    available = {arena for source in fields.values() for arena in source.get(FIELD_ARENAS, ())}
    if not isinstance(layouts, dict) or any(
        not isinstance(key, str) or not key or key in available or not isinstance(raw, dict)
        for key, raw in layouts.items()
    ):
        raise ValueError("전용 지형이 잘못되었거나 공용 전장과 ID가 겹칩니다.")
    available.update(layouts)
    if not isinstance(bindings, dict) or any(
        not isinstance(value, str) or value not in available for value in bindings.values()
    ):
        raise ValueError("장면 전장이 원본 맵에 등록되지 않았습니다.")
    if layouts.keys() - set(bindings.values()):
        raise ValueError("장면에 연결되지 않은 전용 지형입니다.")
    if layouts:
        field[STORY_LAYOUTS] = layouts.copy()
    shared = [key for key in bindings.values() if key not in layouts]
    field[FIELD_ARENAS] = list(dict.fromkeys([*field[FIELD_ARENAS], *shared]))
    field[SCENE_ARENAS] = bindings.copy()
