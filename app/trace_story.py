"""트레이스편 채택 대본의 현재 장면만 전송한다. 진행과 카드 지급은 이동 명령과 함께 저장한다."""
import json
from functools import lru_cache
from pathlib import Path

from app import rule_codes, story_codes
from app.story_journey import REVIEW
from app.domain import story_regions
from app.rule_errors import require

RELEASE = Path(__file__).resolve().parents[1] / ".local" / "trace-story.json"
START = "01.01"
TOWN = "waterknot"
PROGRESS = story_regions.TRACE_PROGRESS
SCENE = story_regions.TRACE_SCENE
CHOICES = "choices"
OPTIONS = "options"
ROUTES = "routes"
NEXT = "next"
LINES = "lines"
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
SPECIES = "species"
ACTOR = "battleActor"
EVENT_ACTION = "traceEvent:"
STORY_SCENE = "storySceneId"
STORY_REQUEST = "storyRequest"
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
    scenes = release()
    key = START
    path = []
    while key in scenes and len(path) < len(scenes):
        path.append(key)
        scene = scenes[key]
        if OPTIONS in scene:
            targets = scene[OPTIONS]
            key = next((target for target in targets if target in choices), next(iter(targets)))
        elif ROUTES in scene:
            routes = scene[ROUTES]
            key = next((target for origin, target in routes.items() if origin in path), None)
        else:
            key = scene.get(NEXT)
    return tuple(path)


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
    record = journey(data.get(PROGRESS, {}))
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
    away = data.get(LAST_MAP) != event[MAP_ID] or bool(point and data.get(POSITION) != point)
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


def begin_encounter(db, player, field, fields, current, event, now):
    from types import SimpleNamespace
    from app.postgres_game_story import begin_battle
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
    return (data.get(story_regions.STORY_ID) == story_regions.TRACE
            and not data.get(story_regions.OPEN_WORLD) and story_regions.REGION_REVIEW not in data)


def view(data):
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
                    stepId=story_codes.COMPLETED, traceLines=ending.get(LINES, []),
                    traceChapter=ending.get(CHAPTER), traceJourney=record, traceReview=review,
                    traceSamples=list(progress.get(SAMPLES, {}).values()), traceTrap=STAGE_TEXT.get(progress.get(TRAP_STATE)))
    scene = release().get(key)
    if not scene:
        return dict(status="CHECKPOINT_MISMATCH", sceneId=key, stepId=key, traceLines=[])
    choices = scene.get(OPTIONS, {})
    pending = [row[SNAPSHOT]["name"] for row in data.get(CARDS, {}).values() if row.get(SOURCE) == CARD_SOURCE]
    return dict(sceneId=key, stepId=key, title=scene[TITLE], traceChapter=scene[CHAPTER],
                traceLines=scene[LINES], traceJourney=record, traceReview=review, traceCards=pending, status=story_codes.WAIT_INPUT,
                requestId=CHOICE_PREFIX + key, op=story_codes.CHOICE if choices else story_codes.SAY,
                options=[dict(id=CHOICE_PREFIX + target, label=label) for target, label in choices.items()],
                action=None if choices else story_codes.ACTION_CONTINUE) | objective(data, key, scene) | challenge(scene)


def grant_card(data, scene, now):
    """해당 장면의 실습 카드만 문해 없이 사용할 수 있다. 기존 카드나 상위 숙련은 유지한다."""
    from app.postgres_game_economy import cards
    key = CARD_REWARDS.get(scene)
    if key is None:
        return
    spec = cards()[key]
    if spec[GRANT] in data[SKILLS]:
        return
    owned = data.setdefault(CARDS, {})
    owned[key] = dict(source=CARD_SOURCE, sourceId=scene, acquiredAt=now,
                      definitionSnapshot=dict(spec, literacyRequired=0))


def act(data, body, now, *, db=None, player=None, field=None, fields=None):
    current = view(data)
    require(current and current.get(REQUEST) and body.stepRequestId == current[REQUEST],
            rule_codes.STALE_STATE, "현재 트레이스 장면을 다시 확인하세요.")
    progress = data.setdefault(PROGRESS, {})
    key = current["sceneId"]
    scene = release()[key]
    event = pending_event(progress, key, scene)
    require(not current.get(TRAVEL) and (not event or field and field[NAME] == event[MAP_ID]),
            rule_codes.INVALID_STATE, "먼저 표시된 이야기 장소로 이동하세요.")
    # 선택 전투의 우회는 같은 장소에서만 허용하며 승리나 분기 이력을 만들지 않는다.
    bypass = event.get(KIND) == BATTLE and BYPASS_LABEL in event and body.action == BYPASS_BATTLE
    if event.get(KIND) and not bypass:
        require(body.action == current[ACTION], rule_codes.INVALID_ACTION, "장면의 현장 행동이 필요합니다.")
        if event[KIND] == BATTLE:
            return begin_encounter(db, player, field, fields, current, event, now)
        complete_interaction(db, player, progress, event, key)
        if event[KIND] != scene[FIELD_EVENT][KIND]:
            return dict(sceneId=key, nextSceneId=key)
    choices = progress.setdefault(CHOICES, [])
    if OPTIONS in scene:
        targets = {CHOICE_PREFIX + target: target for target in scene[OPTIONS]}
        require(body.action in targets, rule_codes.INVALID_STATE, "제시된 경로 중 하나를 선택하세요.")
        target = targets[body.action]
        choices.append(target)
    else:
        if CHECK in scene:
            expected = scene[CHECK][CORRECT]
            if expected is None:
                expected = current["traceJourney"]["captures"] - FIRST_COUNT
            require(body.action == answer_id(expected), rule_codes.STORY_ANSWER_MISMATCH, "현장 기록과 맞지 않습니다. 다시 살펴보세요.")
        else:
            require(bypass or body.action == current[ACTION], rule_codes.INVALID_STATE, "현재 장면을 확인하세요.")
        target = scene.get(NEXT)
        if ROUTES in scene:
            target = next((dest for origin, dest in scene[ROUTES].items() if origin in choices), None)
    require(target in release() or (key in ENDPOINTS and target is None),
            rule_codes.STORY_UNAVAILABLE, "다음 장면의 연결을 확인하세요.")
    if REVIEW not in data:
        grant_card(data, key, now)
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
