"""같은 필드 엔진에서 캐릭터별 실행본과 저장 기록을 연결한다."""
from copy import deepcopy
from functools import lru_cache
import json
from types import SimpleNamespace

from app import field_story_art, story_companions as companions
from app import character_story as story, story_fields, rule_codes, story_codes
from app import story_monsters, story_frames
from app.domain import game_states, story_regions
from app.domain.map_obstacles import OBJECTS
from app.story_engine.runtime import FIXED_BATTLEFIELD, owns_story, reached, validate_request
from app.story_engine.pictures import (
    HOLD_PICTURE, PICTURE, TEXT_ONLY, enter_picture, stage_display,
)
from app.rule_errors import RuleError, require

PROGRESS = "fieldStoryProgress"
FILE = field_story_art.STORY_BOOK
LAST_MAP, POSITION, BATTLE_ID = "lastMapId", "position", "battleId"
SCENE_ID, STORY_SCENE, STORY_REQUEST = "sceneId", "storySceneId", "storyRequest"
MAP, COLUMN, ROW = "mapId", "column", "row"
ID, LABEL = story_frames.ID, story_frames.LABEL
ILLUSTRATION = "illustration"
VISIBLE_DURING_ART = "visibleDuringArt"


def owns_feinn(data):
    return owns_story(data, story_regions.FEINN)


def available(name, fields):
    """공개 샘플이나 불완전한 전용 대본을 선택하지 않도록 필드와 삽화 잠금까지 확인한다."""
    pack = story_fields.packs().get(name)
    if not pack or not fields or not pack[story_fields.FIELDS].keys() <= fields.keys():
        return False
    try:
        book = release(name)
        if not book[story.SCENES]:
            return False
        return field_story_art.ready(name, book)
    except (OSError, KeyError, TypeError, ValueError):
        return False


def key(data):
    if story_regions.REGION_REVIEW in data or data.get(story_regions.OPEN_WORLD):
        return None
    name = data.get(story_regions.STORY_ID)
    return name if name in story_fields.packs() else None


@lru_cache(maxsize=4)
def load(path, modified):
    return json.loads(path.read_bytes())


def release(name):
    path = story_fields.ROOT.parent / FILE.format(name)
    return load(path, path.stat().st_mtime_ns)


def formation(book, pack, progress):
    """진행 중인 경로에서 마지막으로 확정한 합류를 찾는다. 기존 이름 목록 저장도 그대로 읽는다."""
    party = progress[story.PARTY]
    if not party or companions.FORMATION not in pack:
        return []
    route_id, current_id, _, _ = story.current(book, progress)
    if story.JOIN in progress[story.CLEARED]:
        return companions.roster_for_join(pack, current_id, party)
    sequence = book[story.ROUTES][route_id][story.SCENES]
    for scene_id in reversed(sequence[:progress[story.INDEX]]):
        scene = book[story.SCENES][scene_id]
        if scene.get(story.DISBAND):
            break
        if story.PARTY in scene:
            return companions.roster_for_join(pack, scene_id, party)
    raise RuleError(companions.FORMATION_ERROR, "동행 시작 장면을 확인하세요.")


def picture_source(scene, key, progress):
    """유지 구간의 저장에는 URL 대신 작품 안의 장면과 프레임만 남긴다."""
    reference = {field_story_art.SCENE: key}
    if story_frames.FRAMES in scene:
        frame_id, scene = story_frames.current(scene, progress)
        reference[story_frames.FRAME] = frame_id
    directive = scene.get(PICTURE)
    return directive if directive in (HOLD_PICTURE, TEXT_ONLY) else reference


def destination_place(data, scene, places, saved_place):
    """도착지 대신 현재 자리에서 읽어도 되는 장면은 출발 전일 때만 이동을 생략한다.

    출발지와 인접한 한 칸을 벗어나거나 도착한 저장본에는 원래 목적지를 유지한다.
    조회 중 진행 위치는 변경하지 않으며 다음 행동 성공 시 기존 저장 절차로 확정한다.
    """
    destination = scene.get(story.DESTINATION, saved_place)
    if scene.get(story.STAY_AT_ORIGIN) != saved_place:
        return destination
    origin = places[saved_place]
    # 바로 옆에서는 출발지로 안내한다. 읽기는 여전히 정확한 좌표에서만 허용한다.
    point = data.get(POSITION) or {}
    if data.get(LAST_MAP) != origin[MAP] or not all(isinstance(point.get(axis), int) for axis in (COLUMN, ROW)):
        return destination
    if abs(point[COLUMN] - origin[COLUMN]) + abs(point[ROW] - origin[ROW]) <= 1:
        return saved_place
    return destination


def context(data):
    """목표 위치는 조회 사본에서 계산한다. 도착 전에 저장 위치나 보상을 변경하지 않는다."""
    name = key(data)
    pack = story_fields.packs()[name]
    book = release(name)
    saved = data.get(PROGRESS, {})
    progress = deepcopy(saved[name]) if name in saved else story.initial(book)
    require(story.compatible_progress(book, progress), rule_codes.STORY_CHANGED, "저장 버전을 확인하세요.")
    _, _, scene, total = story.current(book, progress)
    place = destination_place(data, scene, pack[story_fields.PLACES], progress[story.PLACE])
    if story_frames.FRAMES in scene:
        _, frame = story_frames.current(scene, progress)
        place = frame.get(story.DESTINATION, place)
    progress[story.PLACE] = place
    target = pack[story_fields.PLACES][place]
    away = progress[story.INDEX] < total and not reached(data, data.get(LAST_MAP), target[MAP], target)
    step = story.project(book, progress, field=True)
    if story_frames.ART in step:
        step[ILLUSTRATION] = field_story_art.illustration(
            name, step[SCENE_ID], step[story_frames.ALT], step[story_frames.ART]
        )
    step[companions.ROSTER] = formation(book, pack, progress)
    return book, progress, step, target, away


def visible_art(data: dict) -> str | None:
    """현재 도착한 장면의 소품만 공개한다. 대본이나 삽화 잠금 오류 때는 조건부 소품을 숨긴다."""
    if not key(data):
        return None
    try:
        _, _, step, _, away = context(data)
    except (KeyError, ValueError, IndexError, TypeError, OSError, RuleError):
        return None
    if away or step[story.STAGE] == story.END:
        return None
    return step.get(story_frames.ART)


def visible_map(data, node):
    """공유 지도와 통행 판정은 유지하고 장면 전용 장식만 플레이어별 응답에서 거른다."""
    view = story_regions.visible_map(data, node, owner=story_fields.owner)
    objects = view.get(OBJECTS, ())
    if not any(VISIBLE_DURING_ART in obj for obj in objects):
        return view

    art = visible_art(data)
    view[OBJECTS] = [
        {key: value for key, value in obj.items() if key != VISIBLE_DURING_ART}
        for obj in objects
        if VISIBLE_DURING_ART not in obj or (art and obj[VISIBLE_DURING_ART] == art)
    ]
    return view


def dialogue_line(line, name=None, step=None):
    """개별 그림은 현재 작품·장면에 연결된 원화만 허용한다."""
    result = dict(actor=line.get("speaker"), text=line["text"])
    return field_story_art.line_display(name, step[SCENE_ID] if step else None, line, result)


def arrived_display(name, book, progress, step):
    """도착한 단계의 사전 확인된 프레임 또는 장면 지시로 표시 결과를 만든다."""
    if ILLUSTRATION in step:
        return stage_display(step.get(PICTURE), step[ILLUSTRATION])
    scenes = book[story.SCENES]
    scene = scenes[step[SCENE_ID]]
    frame = story_frames.current(scene, progress)[1] if story_frames.FRAMES in scene else None
    return field_story_art.scene_display(name, scenes, step[SCENE_ID], progress, automatic=True, frame=frame)


def view(data):
    try:
        book, progress, step, target, away = context(data)
        if not away and step[story.STAGE] == story.BATTLE:
            story_monsters.label(story_fields.packs()[key(data)], key(data), step)
        name = key(data)
        lines = [] if away else [dialogue_line(line, name, step) for line in step.get(story.LINES, [])]
        display = {} if away else arrived_display(name, book, progress, step)
    except (KeyError, ValueError, IndexError, TypeError, OSError, RuleError):
        return dict(status=story.MISMATCH, traceLines=[], traceTrap="저장된 이야기 버전을 확인하세요.")
    title = step[story.TITLE]
    label = f"{step['location']} ({target[COLUMN]}, {target[ROW]})"
    options = [] if away else step[story.OPTIONS]
    result = dict(sceneId=step[SCENE_ID],stepId=step[SCENE_ID],title=title, status=step["status"],
                  characterStory=key(data), traceChapter=step[story.CHAPTER],tracePlace=label,traceTravel=away,
                  traceSamples=step[story.BAG],traceTrap=None if away else step.get(story.FEEDBACK),
                  traceQuestion=None if away else step.get(story.PROMPT), traceLines=lines,
                  traceJourney=dict(completed=step["completed"],total=step["total"],captures=step[story.VICTORIES],
                                    endingReached=step[story.STAGE]==story.END,choices=step[story.CHOICES]),
                  companions=[{k:v for k,v in member.items() if k != companions.HEALTH}
                              for member in step[companions.ROSTER]],
                  companionsText=step[story.PARTY], stage=step[story.STAGE],options=options,
                  requestId=step.get(story.REQUEST),op=story_codes.CHOICE if options else story_codes.SAY)
    if away:
        names = story_fields.packs()[key(data)][story_fields.FIELDS][target[MAP]][story_fields.NAMES]
        result.update(region=dict(position=target,label=label,mapNameTranslations=names))
    result.update(display)
    return result


def act(db, player, field, body, now, fields, *, begin_battle):
    """목표 칸에서만 행동을 받는다. 전투 장면 진행은 전투 정산까지 보류한다."""
    data = player["data"]
    book, progress, step, target, away = context(data)
    require(not away and target[MAP] == field["name"],rule_codes.UNREACHABLE,"목적지까지 이동하세요.")
    validate_request(step, body)
    ids = [option[ID] for option in step[story.OPTIONS]]
    require(body.action in ids,rule_codes.INVALID_ACTION,"현재 선택지를 확인하세요.")
    if step[story.STAGE] == story.BATTLE:
        require(progress[story.PARTY], rule_codes.STORY_UNAVAILABLE, "전투 편성을 확인하세요.")
        name = key(data)
        encounter = story_monsters.encounter(story_fields.packs()[name], name, step, field)
        encounter[companions.ROSTER] = step[companions.ROSTER]
        bindings = field.get(story_fields.SCENE_ARENAS, {})
        if step[SCENE_ID] in bindings:
            encounter[MAP] = target[MAP]
            encounter[FIXED_BATTLEFIELD] = bindings[step[SCENE_ID]]
        state = SimpleNamespace(current_request_id=step[story.REQUEST],step_id=step[SCENE_ID])
        return begin_battle(db,player,field,step[SCENE_ID],state,encounter,now,fields)
    previous = picture_source(book[story.SCENES][step[SCENE_ID]], step[SCENE_ID], progress)
    position = progress[story.INDEX], progress.get(story_frames.FRAME)
    story.resolve(book,progress,step[story.STAGE],ids.index(body.action))
    if position != (progress[story.INDEX], progress.get(story_frames.FRAME)):
        _, next_id, next_scene, _ = story.current(book, progress)
        enter_picture(progress, picture_source(next_scene, next_id, progress), previous)
    if step[story.STAGE] == story.JOIN:
        formation(book, story_fields.packs()[key(data)], progress)
    progress[story.STEP] += 1
    progress[story.REVISION] = book[story.REVISION]
    data.setdefault(PROGRESS,{})[key(data)] = progress
    return {}


def finish(data,battle,outcome):
    book, progress, step, _, away = context(data)
    require(not away and step[story.STAGE]==story.BATTLE and step[SCENE_ID]==battle[STORY_SCENE]
            and step[story.REQUEST]==battle[STORY_REQUEST] and data.get(BATTLE_ID)==battle[ID],
            rule_codes.STORY_CHANGED,"전투와 장면이 일치하지 않습니다.")
    if outcome==game_states.BATTLE_WIN:
        progress[story.CLEARED].append(story.BATTLE)
        progress[story.VICTORIES]+=1
    else:
        progress[story.DEFEATS]+=1
    progress[story.STEP]+=1
    progress[story.REVISION] = book[story.REVISION]
    data.setdefault(PROGRESS,{})[key(data)] = progress
    return data[POSITION]
