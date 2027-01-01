"""경로와 장면을 읽고 선택·소지품·동행·조사 상태를 계산한다. DB와 전투는 호출자가 담당한다."""
from app.story_engine.pictures import HOLD_PICTURE, PICTURE, TEXT_ONLY
from app import story_codes, rule_codes, story_frames
from app.rule_errors import require

REVISION = "revision"
COMPATIBLE_REVISIONS = "compatibleProgressRevisions"
ROUTES, CHOICES, SCENES, DECISIONS = "routes", "choices", "scenes", "decisions"
LINES, VARIANTS, CHAPTER, TITLE = story_frames.LINES, "variants", "chapter", "title"
INQUIRY, PROMPT, OPTIONS, ANSWER, HINT = "inquiry", story_frames.PROMPT, story_frames.OPTIONS, "answer", "hint"
ACTION, REQUEST, STAGE = "action", "requestId", "stage"
PARTY, DISBAND, ENEMY, SPECIES = "party", "disband", "enemy", "species"
INDEX, STEP, CLEARED, BAG = "index", "step", "cleared", story_frames.BAG
GRANTS, ITEM, ITEMS, SKILLS, SKILL, INITIAL = story_frames.GRANTS, "item", "items", "skills", "skill", "initial"
USE, JOIN, SOLVE, CHOOSE, READ, END = "use", "join", story_frames.SOLVE, "choose", story_frames.READ, "end"
BATTLE, ROUND, ERRORS, VICTORIES, DEFEATS = "battle", "round", "errors", "victories", "defeats"
TACTICS, THREAT, COUNTER, MANEUVERS = "tactics", "threat", "counter", "maneuvers"
FEEDBACK = story_frames.FEEDBACK
MAX_ERRORS = 3
REQUEST_PREFIX = "character:"
STAY_AT_ORIGIN = "stayAtOrigin"
SELECT_PREFIX = "select:"
ANSWER_PREFIX = "answer:"
TACTIC_PREFIX = "tactic:"
ATLAS, PLACES, PLACE, DESTINATION, EXITS = "atlas", "places", "place", "destination", "exits"
START, NAME, WALK = "start", "name", "walk"
WALK_PREFIX = "walk:"
MISMATCH = "CHECKPOINT_MISMATCH"


def compatible_progress(book, progress):
    """발행 시 진행 구조가 동일하다고 검증한 이전 판본만 추가로 허용한다."""
    if not isinstance(progress, dict):
        return False
    saved = progress.get(REVISION)
    if not isinstance(saved, str) or not saved:
        return False
    previous = book.get(COMPATIBLE_REVISIONS)
    return saved == book[REVISION] or (isinstance(previous, list) and saved in previous)


def initial(book):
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
    raise ValueError("캐릭터 저장 경로가 현재 대본에 없습니다.")


def actions(labels, prefix):
    return [dict(id=prefix + str(i), label=label) for i, label in enumerate(labels)]


def branches(book, choices):
    return list(dict.fromkeys(route[CHOICES][len(choices)] for route in book[ROUTES]
                              if route[CHOICES][:len(choices)] == choices))


def stage_view(book, progress, key, scene, lines, *, field=False):
    staying = field and scene.get(STAY_AT_ORIGIN) == progress[PLACE]
    if not staying and DESTINATION in scene and scene[DESTINATION] != progress[PLACE]:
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
        if field:
            return dict(stage=BATTLE, enemy=scene[ENEMY], species=scene[SPECIES],
                        options=[dict(id=BATTLE, label=scene[ENEMY] + " 전투 시작")])
        turn = progress.get(ROUND, 0)
        intent = scene[TACTICS][turn]
        return dict(stage=BATTLE, enemy=scene[ENEMY], species=scene[SPECIES], prompt=intent[THREAT],
                    turn=turn + 1, rounds=len(scene[TACTICS]), remaining=MAX_ERRORS - progress.get(ERRORS, 0),
                    options=actions(book[MANEUVERS], TACTIC_PREFIX))
    if key in book[DECISIONS]:
        return dict(stage=CHOOSE, lines=lines, options=actions(branches(book, progress[CHOICES]), SELECT_PREFIX))
    return dict(stage=READ, lines=lines, options=[dict(id=story_codes.ACTION_CONTINUE, label="계속")])


def project(book, progress, *, field=False):
    route_id, key, scene, total = current(book, progress)
    catalog = book[ITEMS] | book[SKILLS]
    result = dict(place=progress[PLACE], location=book[ATLAS][PLACES][progress[PLACE]][NAME], sceneId=key, title=scene[TITLE], chapter=scene[CHAPTER],
                  completed=progress[INDEX], total=total, choices=progress[CHOICES],
                  party=progress[PARTY], bag=[catalog[item] for item in progress[BAG]],
                  victories=progress[VICTORIES], defeats=progress[DEFEATS], feedback=progress.get(FEEDBACK))
    finished = progress[INDEX] == total
    if story_frames.FRAMES in scene:
        result.update(story_frames.project(scene, progress, finished=finished))
        if finished:
            return dict(result, stage=END, status=story_codes.COMPLETED)
    else:
        if scene.get(PICTURE) in (TEXT_ONLY, HOLD_PICTURE):
            result[PICTURE] = scene[PICTURE]
        lines = scene[LINES] if LINES in scene else scene[VARIANTS][route_id]
        if finished:
            return dict(result, stage=END, options=[], lines=lines, status=story_codes.COMPLETED)
        result.update(stage_view(book, progress, key, scene, lines, field=field))
    # 이전 판본의 진행 중 전투도 정산 전까지 같은 요청 키를 사용한다.
    request = f"{REQUEST_PREFIX}{progress[REVISION][:16]}:{key}:{progress[STEP]}"
    return dict(result, requestId=request, status=story_codes.WAIT_INPUT)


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
    _, _, scene, total = current(book, progress)
    if story_frames.FRAMES in scene:
        if story_frames.advance(scene, progress, selected, last_scene=progress[INDEX] + 1 == total):
            progress[INDEX] += 1
            progress[CLEARED] = []
        return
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


