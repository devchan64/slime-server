"""새녘편은 선택한 면담·바위·결말과 현재 장면만 저장한다. 완료한 선택은 되돌리지 않는다."""
import json
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from app import rule_codes, story_codes
from app.domain import story_regions
from app.rule_errors import require

RELEASE = Path(__file__).resolve().parents[1] / ".local" / "saenyeok-story.json"
PROGRESS = "saenyeokProgress"
REVISION = "revision"
ROUTES, CHOICES, SCENES, DECISIONS = "routes", "choices", "scenes", "decisions"
LINES, VARIANTS, CHAPTER, TITLE = "lines", "variants", "chapter", "title"
INQUIRY, PROMPT, OPTIONS, ANSWER, HINT = "inquiry", "prompt", "options", "answer", "hint"
ACTION, REQUEST, STAGE = "action", "requestId", "stage"
PARTY, DISBAND, ENEMY, SPECIES = "party", "disband", "enemy", "species"
INDEX, STEP, CLEARED, BAG = "index", "step", "cleared", "bag"
GRANTS, ITEM, ITEMS, SKILLS, SKILL, INITIAL = "grants", "item", "items", "skills", "skill", "initial"
USE, JOIN, SOLVE, CHOOSE, READ, END = "use", "join", "solve", "choose", "read", "end"
BATTLE, ROUND, ERRORS, VICTORIES, DEFEATS = "battle", "round", "errors", "victories", "defeats"
TACTICS, THREAT, COUNTER, MANEUVERS = "tactics", "threat", "counter", "maneuvers"
FEEDBACK = "feedback"
MAX_ERRORS = 3
REQUEST_PREFIX = "saenyeok:"
SELECT_PREFIX = "select:"
ANSWER_PREFIX = "answer:"
TACTIC_PREFIX = "tactic:"
ATLAS, PLACES, PLACE, DESTINATION, EXITS = "atlas", "places", "place", "destination", "exits"
START, NAME, WALK = "start", "name", "walk"
WALK_PREFIX = "walk:"
MISMATCH = "CHECKPOINT_MISMATCH"


@lru_cache(maxsize=1)
def _load(path, modified):
    return json.loads(path.read_bytes())


def release():
    """공개 샘플에는 비공개 입력이 없어도 된다. 읽기 실패를 진행 초기화로 처리하지 않는다."""
    try:
        return _load(RELEASE, RELEASE.stat().st_mtime_ns)
    except (OSError, ValueError):
        return None


def owns_story(data):
    return (data.get(story_regions.STORY_ID) == story_regions.SAENYEOK
            and story_regions.REGION_REVIEW not in data and not data.get(story_regions.OPEN_WORLD))


def checkpoint(data, book):
    if PROGRESS in data:
        return data[PROGRESS]
    return dict(revision=book[REVISION], index=0, step=0, choices=[], cleared=[],
                place=book[ATLAS][START], party=[], bag=book[INITIAL].copy(), victories=0, defeats=0)


def current(book, progress):
    """아직 선택하지 않은 경로의 공통 구간만 허용한다."""
    choices = progress[CHOICES]
    for route_id, route in enumerate(book[ROUTES]):
        if route[CHOICES][:len(choices)] == choices:
            ids = route[SCENES]
            index = progress[INDEX]
            if not 0 <= index <= len(ids):
                break
            key = ids[min(index, len(ids) - 1)]
            return route_id, key, book[SCENES][key], len(ids)
    raise ValueError("새녘편 저장 경로가 현재 대본에 없습니다.")


def actions(labels, prefix):
    return [dict(id=prefix + str(i), label=label) for i, label in enumerate(labels)]


def branches(book, choices):
    return list(dict.fromkeys(route[CHOICES][len(choices)] for route in book[ROUTES]
                              if route[CHOICES][:len(choices)] == choices))


def stage_view(book, progress, key, scene, lines):
    if DESTINATION in scene and scene[DESTINATION] != progress[PLACE]:
        places = book[ATLAS][PLACES]
        exits = places[progress[PLACE]][EXITS]
        return dict(stage=WALK, destination=scene[DESTINATION], places=places,
                    options=[dict(id=WALK_PREFIX + str(i), label=places[i][NAME], place=i) for i in exits])
    cleared = progress[CLEARED]
    if ITEM in scene and USE not in cleared:
        return dict(stage=USE, options=[dict(id=USE, label=book[ITEMS][scene[ITEM]] + " 사용")])
    if INQUIRY in scene and SOLVE not in cleared:
        task = scene[INQUIRY]
        return dict(stage=SOLVE, prompt=task[PROMPT], skill=book[SKILLS][task[SKILL]],
                    options=actions(task[OPTIONS], ANSWER_PREFIX))
    if PARTY in scene and JOIN not in cleared:
        return dict(stage=JOIN, prompt=lines[0]["text"],
                    options=[dict(id=JOIN, label=" · ".join(scene[PARTY]) + " 동행 확정")])
    if ENEMY in scene and BATTLE not in cleared:
        turn = progress.get(ROUND, 0)
        intent = scene[TACTICS][turn]
        return dict(stage=BATTLE, enemy=scene[ENEMY], species=scene[SPECIES], prompt=intent[THREAT],
                    turn=turn + 1, rounds=len(scene[TACTICS]), remaining=MAX_ERRORS - progress.get(ERRORS, 0),
                    options=actions(book[MANEUVERS], TACTIC_PREFIX))
    if key in book[DECISIONS]:
        return dict(stage=CHOOSE, lines=lines, options=actions(branches(book, progress[CHOICES]), SELECT_PREFIX))
    return dict(stage=READ, lines=lines, options=[dict(id=story_codes.ACTION_CONTINUE, label="계속")])


def project(book, progress):
    route_id, key, scene, total = current(book, progress)
    lines = scene[LINES] if LINES in scene else scene[VARIANTS][route_id]
    catalog = book[ITEMS] | book[SKILLS]
    result = dict(place=progress[PLACE], location=book[ATLAS][PLACES][progress[PLACE]][NAME], sceneId=key, title=scene[TITLE], chapter=scene[CHAPTER],
                  completed=progress[INDEX], total=total, choices=progress[CHOICES],
                  party=progress[PARTY], bag=[catalog[item] for item in progress[BAG]],
                  victories=progress[VICTORIES], defeats=progress[DEFEATS], feedback=progress.get(FEEDBACK))
    if progress[INDEX] == total:
        return dict(result, stage=END, options=[], lines=lines, status=story_codes.COMPLETED)
    request = f"{REQUEST_PREFIX}{book[REVISION][:16]}:{key}:{progress[STEP]}"
    return dict(result, requestId=request, status=story_codes.WAIT_INPUT,
                **stage_view(book, progress, key, scene, lines))


def view(data):
    book = release()
    if not book:
        return None
    try:
        progress = checkpoint(data, book)
        if progress[REVISION] == book[REVISION]:
            return project(book, progress)
    except (IndexError, KeyError, TypeError, ValueError):
        pass
    return dict(status=MISMATCH, options=[])


def defend(progress, scene, tactic):
    """선공을 막고 동료를 보호해 퇴로를 확보한다. 패배하면 해당 접전의 첫 수부터 다시 시도한다."""
    require(progress[PARTY], rule_codes.INVALID_STATE, "동행을 먼저 확인하세요.")
    turn = progress.get(ROUND, 0)
    intent = scene[TACTICS][turn]
    if tactic != intent[COUNTER]:
        progress[ERRORS] = progress.get(ERRORS, 0) + 1
        progress[FEEDBACK] = intent[HINT]
        if progress[ERRORS] >= MAX_ERRORS:
            progress[DEFEATS] += 1
            progress[ERRORS] = progress[ROUND] = 0
            progress[FEEDBACK] = "퇴로가 막혀 물러났습니다. 대열을 정비하고 다시 시도하세요."
        return
    progress[ROUND] = turn + 1
    if progress[ROUND] == len(scene[TACTICS]):
        progress[VICTORIES] += 1
        progress[CLEARED].append(BATTLE)
        progress[FEEDBACK] = "동료들이 무사히 빠져나왔습니다."


def resolve(book, progress, stage, selected):
    _, _, scene, _ = current(book, progress)
    progress.pop(FEEDBACK, None)
    if stage == WALK:
        progress[PLACE] = book[ATLAS][PLACES][progress[PLACE]][EXITS][selected]
    elif stage == BATTLE:
        defend(progress, scene, selected)
    elif stage == SOLVE:
        task = scene[INQUIRY]
        require(task[SKILL] in progress[BAG], rule_codes.INVALID_STATE, "조사 기술을 확인하세요.")
        if selected == task[ANSWER]:
            progress[CLEARED].append(stage)
        else:
            progress[FEEDBACK] = task[HINT]
    elif stage == USE:
        require(scene[ITEM] in progress[BAG], rule_codes.INVALID_STATE, "이야기 소지품을 확인하세요.")
        progress[CLEARED].append(stage)
    elif stage == JOIN:
        progress[PARTY] = list(scene[PARTY])
        progress[CLEARED].append(stage)
    elif stage in (READ, CHOOSE):
        if stage == CHOOSE:
            progress[CHOICES].append(branches(book, progress[CHOICES])[selected])
        for grant in scene.get(GRANTS, ()):
            if grant not in progress[BAG]:
                progress[BAG].append(grant)
        if scene.get(DISBAND):
            progress[PARTY] = []
        progress[INDEX] += 1
        progress[CLEARED] = []
        progress.pop(ROUND, None)
        progress.pop(ERRORS, None)
    else:
        raise ValueError("지원하지 않는 새녘편 단계")


def act(data, body):
    """현재 서버가 제시한 행동만 수락한다. 실패하면 기존 진행과 소지품을 보존한다."""
    book = release()
    require(book and owns_story(data), rule_codes.STORY_UNAVAILABLE, "새녘편 실행 입력을 확인하세요.")
    progress = deepcopy(checkpoint(data, book))
    try:
        require(progress[REVISION] == book[REVISION], rule_codes.STORY_CHANGED, "저장한 대본 버전을 확인하세요.")
        step = project(book, progress)
    except (IndexError, KeyError, TypeError, ValueError):
        require(False, rule_codes.STORY_CHANGED, "새녘편 저장 기록을 확인하세요.")
    require(step.get(REQUEST) and body.stepRequestId == step[REQUEST],
            rule_codes.STALE_STATE, "새녘의 현재 장면을 확인하세요.")
    options = [option["id"] for option in step[OPTIONS]]
    require(body.action in options, rule_codes.INVALID_ACTION, "현재 장면의 행동을 선택하세요.")
    resolve(book, progress, step[STAGE], options.index(body.action))
    progress[STEP] += 1
    data[PROGRESS] = progress
    return {}


REVIEW_GENERATION = "saenyeokReviewGeneration"


def session_allowed(data, session, garam):
    """검수 선택은 해당 세션 세대에 한정한다. 정상 플레이는 본편 완료 기록을 확인한다."""
    from app.application.costumes import garam_completed

    generation = data.get(REVIEW_GENERATION)
    if generation is not None and generation == session.get("generation"):
        return True
    return bool(garam and garam_completed(garam))
