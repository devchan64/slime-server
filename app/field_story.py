"""같은 필드 엔진에서 캐릭터별 실행본과 저장 기록을 연결한다."""
from copy import deepcopy
from functools import lru_cache
import json
from types import SimpleNamespace

from app import field_story_art, story_companions as companions
from app import character_story as story, story_fields, rule_codes, story_codes
from app.domain import game_states, story_regions
from app.story_engine.runtime import reached, validate_request
from app.rule_errors import RuleError, require

PROGRESS = "fieldStoryProgress"
FILE = "{}-story.json"
LAST_MAP, POSITION, BATTLE_ID = "lastMapId", "position", "battleId"
SCENE_ID, STORY_SCENE, STORY_REQUEST = "sceneId", "storySceneId", "storyRequest"
MAP, COLUMN, ROW = "mapId", "column", "row"
SPECIES, HP = "species", "hp"
ID, LABEL = "id", "label"
BATTLE_STATS = "battleStats"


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


def context(data):
    """목표 위치는 조회 사본에서 계산한다. 도착 전에 저장 위치나 보상을 변경하지 않는다."""
    name = key(data)
    pack = story_fields.packs()[name]
    book = release(name)
    saved = data.get(PROGRESS, {})
    progress = deepcopy(saved[name]) if name in saved else story.initial(book)
    require(story.compatible_progress(book, progress), rule_codes.STORY_CHANGED, "저장 버전을 확인하세요.")
    _, _, scene, total = story.current(book, progress)
    place = scene.get(story.DESTINATION, progress[story.PLACE])
    progress[story.PLACE] = place
    target = pack[story_fields.PLACES][place]
    away = progress[story.INDEX] < total and not reached(data, data.get(LAST_MAP), target[MAP], target)
    step = story.project(book, progress, field=True)
    step[companions.ROSTER] = formation(book, pack, progress)
    return book, progress, step, target, away


def view(data):
    try:
        _, _, step, target, away = context(data)
    except (KeyError, ValueError, IndexError, TypeError, OSError, RuleError):
        return dict(status=story.MISMATCH, traceLines=[], traceTrap="저장된 이야기 버전을 확인하세요.")
    title = step[story.TITLE]
    label = f"{step['location']} ({target[COLUMN]}, {target[ROW]})"
    options = [] if away else step[story.OPTIONS]
    result = dict(sceneId=step[SCENE_ID],stepId=step[SCENE_ID],title=title, status=step["status"],
                  characterStory=key(data), traceChapter=step[story.CHAPTER],tracePlace=label,traceTravel=away,
                  traceSamples=step[story.BAG],traceTrap=step.get(story.FEEDBACK),
                  traceQuestion=step.get(story.PROMPT), traceLines=[] if away else [
                      dict(actor=line.get("speaker"),text=line["text"]) for line in step.get(story.LINES,[])],
                  traceJourney=dict(completed=step["completed"],total=step["total"],captures=step[story.VICTORIES],
                                    endingReached=step[story.STAGE]==story.END,choices=step[story.CHOICES]),
                  companions=[{k:v for k,v in member.items() if k != companions.HEALTH}
                              for member in step[companions.ROSTER]],
                  companionsText=step[story.PARTY], stage=step[story.STAGE],options=options,
                  requestId=step.get(story.REQUEST),op=story_codes.CHOICE if options else story_codes.SAY)
    if away:
        names = story_fields.packs()[key(data)][story_fields.FIELDS][target[MAP]][story_fields.NAMES]
        result.update(region=dict(position=target,label=label,mapNameTranslations=names))
    else:
        picture = field_story_art.illustration(key(data), step[SCENE_ID], title)
        if picture:
            result.update(illustration=picture)
    return result


def act(db, player, field, body, now, fields):
    """목표 칸에서만 행동을 받는다. 전투 장면 진행은 전투 정산까지 보류한다."""
    from app.postgres_game_story import FIXED_BATTLEFIELD, begin_battle
    data = player["data"]
    book, progress, step, target, away = context(data)
    require(not away and target[MAP] == field["name"],rule_codes.UNREACHABLE,"목적지까지 이동하세요.")
    validate_request(step, body)
    ids = [option[ID] for option in step[story.OPTIONS]]
    require(body.action in ids,rule_codes.INVALID_ACTION,"현재 선택지를 확인하세요.")
    if step[story.STAGE] == story.BATTLE:
        species = step[SPECIES]
        require(progress[story.PARTY] and species in field[SPECIES], rule_codes.STORY_UNAVAILABLE,"전투 편성을 확인하세요.")
        stats = story_fields.packs()[key(data)][BATTLE_STATS].get(species)
        require(stats, rule_codes.STORY_UNAVAILABLE, "스토리 전투 능력치를 확인하세요.")
        encounter = dict(battleActor=species,monsterStats=stats)
        encounter[companions.ROSTER] = step[companions.ROSTER]
        bindings = field.get(story_fields.SCENE_ARENAS, {})
        if step[SCENE_ID] in bindings:
            encounter[MAP] = target[MAP]
            encounter[FIXED_BATTLEFIELD] = bindings[step[SCENE_ID]]
        state = SimpleNamespace(current_request_id=step[story.REQUEST],step_id=step[SCENE_ID])
        return begin_battle(db,player,field,step[SCENE_ID],state,encounter,now,fields)
    story.resolve(book,progress,step[story.STAGE],ids.index(body.action))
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
