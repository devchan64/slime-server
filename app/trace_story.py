"""트레이스편 채택 대본의 현재 장면만 전송한다. 진행과 카드 지급은 이동 명령과 함께 저장한다."""
import json
from functools import lru_cache
from pathlib import Path

from app import character_story, field_story_art, rule_codes, story_codes, story_frames
from app.story_engine.pictures import PICTURE, TEXT_ONLY, HOLD_PICTURE, enter_picture
from app.item_catalog import cards
from app.story_journey import REVIEW
from app.domain import story_regions
from app.story_engine import routes, runtime, pictures
from app.story_engine.routes import NEXT, OPTIONS, ROUTES
from app.rule_errors import require

RELEASE = Path(__file__).resolve().parents[1] / ".local" / "trace-story.json"
START = "01.01"
TOWN = "waterknot"
PROGRESS = story_regions.TRACE_PROGRESS
SCENE = story_regions.TRACE_SCENE
CHOICES = "choices"
LINES = "lines"
TRACE_LINES = "traceLines"
SCENE_ID = "sceneId"
REQUIRES_CHOICE = "requiresChoice"
TITLE = "title"
CHAPTER = "chapter"
CARD_REWARDS = {"01.11": "monster-lore-card", "02.07": "scouting-card"}
CARD_SOURCE = "trace_story"
CARDS = "skillCards"
SKILLS = "skills"
GRANT = "grantsSkill"
SNAPSHOT = "definitionSnapshot"
SOURCE = "source"
SOURCE_ID = "sourceId"
REQUEST = "requestId"
CHOICE_PREFIX = "trace:"
REPLAY = CHOICE_PREFIX + "replay"
HISTORY = "traceCompletedRuns"
REPLAY_ACTION = "traceReplayAction"
ENDING_REACHED = "endingReached"
ENDPOINTS = {"56.12", "57.12", "58.12"}


FIELD_EVENT = "fieldEvent"
MAP_ID = "mapId"
LAST_MAP = "lastMapId"
POSITION = "position"
NAME = "name"
KIND = "kind"
LABEL = "label"
BATTLE = "battle"
BYPASS_LABEL = "bypassLabel"
BYPASS_BATTLE = CHOICE_PREFIX + "bypassBattle"
GATHER = "gather"
SAMPLE = "sample"
SETUP = "setup"
CAPTURE = "capture"
HANDOVER = "handover"
TRAP = "folding-trap"
TRAP_STATE = "trapState"
SAMPLES = "samples"
VICTORY = "victory"
RESULT_SCENE = "pictureResultScene"
RESULT_SUFFIX = ":result"
WALK = "walk"
FIGHT = "fight"
JOURNEY = "traceJourney"
SPECIES = "species"
ACTOR = runtime.BATTLE_ACTOR
EVENT_ACTION = "traceEvent:"
STORY_SCENE = runtime.BATTLE_SCENE
STORY_REQUEST = runtime.BATTLE_REQUEST
ACTION = "action"
TRAVEL = "traceTravel"
TRAP_ACTIONS = {SETUP: "접이식 덫 다시 설치", CAPTURE: "슬라임 포획 후 두 핵 확인"}
PRIOR_STAGE = {CAPTURE: SETUP, HANDOVER: CAPTURE}
STAGE_TEXT = {SETUP: "덫 설치 완료", CAPTURE: "슬라임 생포 · 인계 대기", HANDOVER: "슬라임 인계 완료"}


RELEASE_ANIMAL = "release"
ENDING = "ending"
FINISHED_AT = "finishedAt"
CHECK = "check"
QUESTION = "question"
ANSWERS = "answers"
CORRECT = "correct"
ANSWER_PREFIX = "traceAnswer:"
FIRST_COUNT = 3
FIRST_TRADE = {"07.07"}
STORY_TITLE = "슬라임이 사라진 봄"
STORY_NUMBER = 2
PRIOR_STAGE[RELEASE_ANIMAL] = CAPTURE
STAGE_TEXT[RELEASE_ANIMAL] = "슬라임 방사 완료"


@lru_cache(maxsize=64)
def route(choices):
    """미선택 구간은 분량이 같은 첫 경로로 계산하고 실제로 지나온 장면만 기록에 쓴다."""
    return routes.preview(release(), START, choices)


def journey(progress):
    """기존 저장본도 장면과 선택 기록으로 복원한다. 인계와 방사는 포획으로 중복 계산하지 않는다."""
    choices = tuple(progress.get(CHOICES, []))
    path = route(choices)
    key = progress.get(SCENE, START)
    done = key is None and path and path[-1] == progress.get(ENDING)
    count = len(path) if done else path.index(key) if key in path else 0
    scenes = release()
    catches = sum(scenes[k].get(FIELD_EVENT, {}).get(KIND) == CAPTURE for k in path[:count])
    return dict(completed=count, total=len(path), captures=catches, endingReached=bool(done),
                choices=[scenes[k][CHAPTER] for k in choices if k in scenes])


def achievement_progress(data):
    # 새 회차를 시작해도 달성한 완결 업적은 유지한다.
    history = data.get(HISTORY)
    record = journey(history[-1] if history else data.get(PROGRESS, {}))
    count, total = record["completed"], record["total"]
    return dict(number=STORY_NUMBER, storyId=story_regions.TRACE, completed=count, total=total,
                percent=count * 100 // max(1, total), endingReached=record["endingReached"])


def answer_id(index):
    return ANSWER_PREFIX + str(index)


def challenge(scene):
    check = scene.get(CHECK)
    if not check:
        return {}
    return dict(traceQuestion=check[QUESTION], action=None, op=story_codes.CHOICE,
                options=[dict(id=answer_id(i), label=label) for i, label in enumerate(check[ANSWERS])])


def pending_event(progress, key, scene):
    """이전 대본에서 설치·포획 사이에 저장한 캐릭터는 빠진 절차부터 같은 장면에서 진행한다."""
    event = scene.get(FIELD_EVENT, {})
    kind = event.get(KIND)
    if kind == BATTLE and progress.get(VICTORY) == key:
        return {k: v for k, v in event.items() if k not in (KIND, LABEL)}
    stage = progress.get(TRAP_STATE)
    if kind in PRIOR_STAGE and stage not in (SETUP, CAPTURE):
        return dict(event, kind=SETUP, label=TRAP_ACTIONS[SETUP])
    if kind in (HANDOVER, RELEASE_ANIMAL) and stage == SETUP:
        return dict(event, kind=CAPTURE, label=TRAP_ACTIONS[CAPTURE])
    return event


def trap_status(progress, key):
    if progress.get(TRAP_STATE) == CAPTURE and key not in FIRST_TRADE:
        return "슬라임 생포 · 방사 대기"
    return STAGE_TEXT.get(progress.get(TRAP_STATE))


def objective(data, key, scene):
    """장면 위치는 서버의 마지막 이동 결과로만 판정한다. 저장된 승리로 재전을 막는다."""
    progress = data.get(PROGRESS, {})
    event = pending_event(progress, key, scene)
    if not event:
        return {}
    kind = event.get(KIND)
    point = event.get(POSITION)
    away = not runtime.reached(data, data.get(LAST_MAP), event[MAP_ID], point)
    label = event[NAME]
    if point:
        label += f" ({point['column']}, {point['row']})"
    result = dict(tracePlace=label, traceTravel=away, traceAction=event.get(LABEL) if kind else None,
                  traceSamples=list(progress.get(SAMPLES, {}).values()),
                  traceTrap=trap_status(progress, key))
    if away:
        result.update(region=dict(label=label, position=dict(mapId=event[MAP_ID], **(point or dict(column=15, row=15)))))
    if kind:
        result.update(action=EVENT_ACTION + kind, requestId=CHOICE_PREFIX + key + ":" + kind)
    if kind == BATTLE and BYPASS_LABEL in event:
        result.update(options=[dict(id=BYPASS_BATTLE, label=event[BYPASS_LABEL])])
    return result


def complete_interaction(db, player, progress, event, key):
    """채집물은 거래용 가방과 분리한 이야기 표본이다. 덫은 포획 뒤 인계까지 유지한다."""
    kind = event.get(KIND)
    if kind == GATHER:
        progress.setdefault(SAMPLES, {})[key] = event[SAMPLE]
    elif kind == SETUP:
        equipment = db.execute(
            """SELECT id FROM game.equipment_instances WHERE owner_player_id=%s
               AND definition_id=%s AND current_durability>0 AND retired_at IS NULL AND reservation_id IS NULL""", (player["id"], TRAP)
        ).fetchone()
        require(equipment, rule_codes.INVALID_STATE, "사용 가능한 접이식 덫이 필요합니다.")
        progress[TRAP_STATE] = SETUP
    elif kind in PRIOR_STAGE:
        require(progress.get(TRAP_STATE) == PRIOR_STAGE[kind], rule_codes.INVALID_STATE,
                "덫 설치와 포획 순서를 확인하세요.")
        progress[TRAP_STATE] = kind


def begin_encounter(db, player, field, fields, current, event, now, *, begin_battle):
    from types import SimpleNamespace

    require(begin_battle is not None, rule_codes.STORY_UNAVAILABLE, "스토리 전투를 시작할 수 없습니다.")
    species = event[SPECIES]
    require(species in field["species"], rule_codes.STORY_UNAVAILABLE, "대상 몬스터를 확인하세요.")
    # 퇴로를 확보하는 단독 접전이다. 종별 행동은 유지하고 저지에 필요한 체력만 제한한다.
    stats = field["species"][species]
    encounter = dict(battleActor=species, monsterStats=dict(hp=min(6, stats["hp"]), attack=2, defense=0))
    state = SimpleNamespace(current_request_id=current[REQUEST], step_id=current["stepId"])
    return begin_battle(db, player, field, current["sceneId"], state, encounter, now, fields)


def finish_encounter(data, battle, outcome):
    from app.domain import game_states
    step = view(data)
    require(step and step["sceneId"] == battle[STORY_SCENE] and step.get(REQUEST) == battle[STORY_REQUEST]
            and step.get(ACTION) == EVENT_ACTION + BATTLE and data.get("battleId") == battle["id"],
            rule_codes.STORY_CHANGED, "전투와 트레이스 장면이 일치하지 않습니다.")
    if outcome == game_states.BATTLE_WIN:
        data[PROGRESS][VICTORY] = step["sceneId"]
    return data[POSITION]


@lru_cache(maxsize=1)
def release():
    if not RELEASE.is_file():
        return {}
    return json.loads(RELEASE.read_text())


def enabled():
    return START in release()


def owns_story(data):
    return runtime.owns_story(data, story_regions.TRACE)


def require_garam_clear(session, roster):
    """기존 선택 캐릭터의 재입장과 장면 명령도 소유 계정의 해금을 확인한다."""
    from app.application.story_completion import unlocks_character_stories

    owner = next((row for row in roster if row["id"] == session["user_id"]), None)
    require(unlocks_character_stories(owner), rule_codes.STORY_LOCKED, "가람편을 먼저 완료하세요.", 403)


def replay_offer(data, record):
    """검수 세션에는 재시작을 노출하지 않는다. 물매듭 도착 후에만 요청을 발급한다."""
    if (not record[ENDING_REACHED] or REVIEW in data or story_regions.REGION_REVIEW in data
            or story_regions.current_story(data) != story_regions.TRACE):
        return {}
    if data.get(LAST_MAP) != TOWN:
        return dict(traceReplayTravel=True)
    return dict(traceReplayAction=REPLAY, requestId=f"{REPLAY}:{len(data.get(HISTORY, []))}")


def start_next_run(data, current, body, field):
    """완결 명령과 분리하여 현재 회차의 유효한 재시작 요청만 한 번 처리한다."""
    require(current and current.get(REPLAY_ACTION) == REPLAY and field and field[NAME] == TOWN
            and current[REQUEST] == body.stepRequestId,
            rule_codes.STALE_STATE, "완결 후 물매듭에서 다시 시작할 수 있습니다.")
    finished = data[PROGRESS]
    data.setdefault(HISTORY, []).append(finished)
    data[PROGRESS] = {SCENE: START}
    return dict(sceneId=finished[ENDING], nextSceneId=START)


def reading_lines(scene, progress):
    """현재 회차에서 선택한 지문과 공통 대사만 보낸다. 실행본 캐시는 변경하지 않는다."""
    choices = progress.get(CHOICES, ())
    result = []
    for line in scene.get(LINES, ()):
        if REQUIRES_CHOICE not in line:
            result.append(line)
        elif line[REQUIRES_CHOICE] in choices:
            result.append({key: value for key, value in line.items() if key != REQUIRES_CHOICE})
    return result


def result_pending(progress, key):
    return progress.get(RESULT_SCENE) == key


def illustrated_lines(scene, progress, result):
    """이동 중과 판정 전에는 결과를 숨긴다. 원문 위치를 먼저 계산하고 선택한 발화만 반환한다."""
    key = result[SCENE_ID]
    choices = progress.get(CHOICES, ())
    won = progress.get(VICTORY) == key
    confirmed = result_pending(progress, key)
    event = scene.get(FIELD_EVENT, {})
    gated = CHECK in scene or KIND in event
    lines = result[TRACE_LINES]
    if result.get(TRAVEL):
        return lines[:1] if gated else lines
    if gated and not (won or confirmed):
        # 문항은 지문을 먼저 읽고 답한다. 현장 행동은 실행 뒤 해당 지문으로 이어진다.
        return lines[:-1] if CHECK in scene else lines[:1]
    outcome = FIGHT if won else WALK if confirmed else None
    cue = pictures.selected_cue(scene, choices, result[JOURNEY][pictures.CAPTURES], outcome)
    # 앞서 읽은 지문을 되풀이하지 않고 판정 뒤 첫 발화부터 이어 간다.
    offset = len(lines) - 1 if CHECK in scene else int(gated and len(lines) > 1)
    lines = lines[offset:]
    if cue is None:
        return lines
    before = scene[LINES][:cue[pictures.START_LINE] - 1]
    first = max(0, len(reading_lines({LINES: before}, progress)) - offset)
    return [line if i < first else dict(line, picture=cue[PICTURE], alt=cue[story_frames.ALT])
            for i, line in enumerate(lines)]


def view(data):
    """기존 대본은 그대로 반환하고 도착 후 선택 조건을 통과한 발화만 그림과 연결한다."""
    result = _step(data)
    if not result:
        return result
    key = result[SCENE_ID]
    scenes = release()
    if key not in scenes:
        return result
    try:
        away = result.get(TRAVEL)
        if not away and PICTURE in scenes[key]:
            result.update(field_story_art.scene_display(
                story_regions.TRACE, scenes, key, data.get(PROGRESS, {}), automatic=False
            ))
        if pictures.CUES in scenes[key]:
            result[TRACE_LINES] = illustrated_lines(scenes[key], data.get(PROGRESS, {}), result)
        lines = result[TRACE_LINES]
        for index, line in enumerate(lines):
            if PICTURE in line:
                plain = {k: v for k, v in line.items() if k not in (PICTURE, story_frames.ALT)}
                lines[index] = plain if away else field_story_art.line_display(story_regions.TRACE, key, line, plain)
    except (KeyError, ValueError, TypeError, OSError):
        return dict(status=character_story.MISMATCH, sceneId=key, stepId=key, traceLines=[])
    return result


def _step(data):
    if not owns_story(data):
        return None
    progress = data.get(PROGRESS, {})
    key = progress.get(SCENE, START)
    record = journey(progress)
    review = REVIEW in data
    if key is None:
        last = progress[ENDING]
        ending = release().get(last, {})
        return dict(status=story_codes.COMPLETED, title=STORY_TITLE, sceneId=last,
                    stepId=story_codes.COMPLETED, traceLines=reading_lines(ending, progress),
                    traceChapter=ending.get(CHAPTER), traceJourney=record, traceReview=review,
                    traceSamples=list(progress.get(SAMPLES, {}).values()), traceTrap=STAGE_TEXT.get(progress.get(TRAP_STATE))) | replay_offer(data, record)
    scene = release().get(key)
    if not scene:
        return dict(status=character_story.MISMATCH, sceneId=key, stepId=key, traceLines=[])
    choices = scene.get(OPTIONS, {})
    pending = [row[SNAPSHOT]["name"] for row in data.get(CARDS, {}).values() if row.get(SOURCE) == CARD_SOURCE]
    if result_pending(progress, key):
        return dict(sceneId=key, stepId=key, title=scene[TITLE], traceChapter=scene[CHAPTER],
                    traceLines=reading_lines(scene, progress), traceJourney=record, traceReview=review,
                    traceCards=pending, status=story_codes.WAIT_INPUT, requestId=CHOICE_PREFIX + key + RESULT_SUFFIX,
                    op=story_codes.SAY, options=[], action=story_codes.ACTION_CONTINUE)
    return dict(sceneId=key, stepId=key, title=scene[TITLE], traceChapter=scene[CHAPTER],
                traceLines=reading_lines(scene, progress), traceJourney=record, traceReview=review, traceCards=pending, status=story_codes.WAIT_INPUT,
                requestId=CHOICE_PREFIX + key, op=story_codes.CHOICE if choices else story_codes.SAY,
                options=[dict(id=CHOICE_PREFIX + target, label=label) for target, label in choices.items()],
                action=None if choices else story_codes.ACTION_CONTINUE) | objective(data, key, scene) | challenge(scene)


def grant_card(data, scene, now):
    """해당 장면의 실습 카드만 문해 없이 사용할 수 있다. 기존 카드나 상위 숙련은 유지한다."""
    key = CARD_REWARDS.get(scene)
    if key is None or data.get(HISTORY) or key in data.get(CARDS, {}):
        return
    spec = cards()[key]
    if spec[GRANT] in data[SKILLS]:
        return
    owned = data.setdefault(CARDS, {})
    owned[key] = dict(source=CARD_SOURCE, sourceId=scene, acquiredAt=now,
                      definitionSnapshot=dict(spec, literacyRequired=0))


def act(data, body, now, *, db=None, player=None, field=None, fields=None, begin_battle=None):
    """전투 장면에서는 호출자가 제공한 전투 시작 함수를 같은 명령 안에서 실행한다."""
    current = view(data)
    if body.action == REPLAY:
        return start_next_run(data, current, body, field)
    runtime.validate_request(current, body)
    progress = data.setdefault(PROGRESS, {})
    key = current["sceneId"]
    scene = release()[key]
    reading_result = result_pending(progress, key)
    event = {} if reading_result else pending_event(progress, key, scene)
    require(not current.get(TRAVEL) and (not event or field and field[NAME] == event[MAP_ID]),
            rule_codes.INVALID_STATE, "먼저 표시된 이야기 장소로 이동하세요.")
    # 선택 전투의 우회는 같은 장소에서만 허용하며 승리나 분기 이력을 만들지 않는다.
    bypass = event.get(KIND) == BATTLE and BYPASS_LABEL in event and body.action == BYPASS_BATTLE
    if event.get(KIND) and not bypass:
        require(body.action == current[ACTION], rule_codes.INVALID_ACTION, "장면의 현장 행동이 필요합니다.")
        if event[KIND] == BATTLE:
            return begin_encounter(db, player, field, fields, current, event, now, begin_battle=begin_battle)
        complete_interaction(db, player, progress, event, key)
        if event[KIND] != scene[FIELD_EVENT][KIND]:
            return dict(sceneId=key, nextSceneId=key)
    choices = progress.get(CHOICES, [])
    if OPTIONS in scene:
        targets = {CHOICE_PREFIX + target: target for target in scene[OPTIONS]}
        require(body.action in targets, rule_codes.INVALID_STATE, "제시된 경로 중 하나를 선택하세요.")
        target = routes.successor(scene, (targets[body.action],))
    else:
        if CHECK in scene and not reading_result:
            expected = scene[CHECK][CORRECT]
            if expected is None:
                expected = current["traceJourney"]["captures"] - FIRST_COUNT
            require(body.action == answer_id(expected), rule_codes.STORY_ANSWER_MISMATCH, "현장 기록과 맞지 않습니다. 다시 살펴보세요.")
        else:
            require(bypass or body.action == current[ACTION], rule_codes.INVALID_STATE, "현재 장면을 확인하세요.")
        target = routes.successor(scene, choices)
    require(target in release() or (key in ENDPOINTS and target is None),
            rule_codes.STORY_UNAVAILABLE, "다음 장면의 연결을 확인하세요.")
    # 결과를 보여 주는 후속 요청은 별도 키로 보호해 재접속·재시도 시 보상과 현장 행동을 반복하지 않는다.
    if pictures.CUES in scene and not reading_result and (CHECK in scene or KIND in event):
        progress[RESULT_SCENE] = key
        return dict(sceneId=key, nextSceneId=key)
    progress.pop(RESULT_SCENE, None)
    if REVIEW not in data:
        grant_card(data, key, now)
    if OPTIONS in scene:
        choices.append(target)
    progress[CHOICES] = choices
    if target is not None:
        directive = scene.get(PICTURE)
        previous = directive if directive in (TEXT_ONLY, HOLD_PICTURE) else {field_story_art.SCENE: key}
        enter_picture(progress, release()[target].get(PICTURE), previous)
    progress[SCENE] = target
    if target is None:
        progress[ENDING] = key
        progress[FINISHED_AT] = now
    return dict(sceneId=key, nextSceneId=target)


def card_level(data, key, row):
    if row.get(SOURCE) != CARD_SOURCE:
        return 0
    require(owns_story(data) and CARD_REWARDS.get(row.get(SOURCE_ID)) == key,
            rule_codes.INVALID_STATE, "트레이스편에서 받은 카드인지 확인하세요.")
    return 1
