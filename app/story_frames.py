"""필드 장면 안에서 읽는 단위와 필수 입력을 분리한다. 화면 번호와 문장은 저장 키가 아니다."""
from app import story_codes, rule_codes
from app.rule_errors import require
from app.story_engine.pictures import HOLD_PICTURE, PICTURE, TEXT_ONLY

FRAMES, ENTRY, FRAME = "frames", "entry", "frame"
LINES, ART, ALT = "lines", "art", "alt"
OPTIONS, PROMPT, NEXT = "options", "prompt", "next"
ID, LABEL, FEEDBACK = "id", "label", "feedback"
VISITED, REQUIRES = "visited", "requires"
GRANTS, BAG = "grants", "bag"
READ, SOLVE = "read", "solve"


def current(scene, progress):
    key = progress.get(FRAME, scene[ENTRY])
    return key, scene[FRAMES][key]


def available(frame, visited):
    """조사 지점을 다시 볼 수 있다. 필요한 관측을 모두 마칠 때까지 합류 입력은 노출하지 않는다."""
    return [choice for choice in frame[OPTIONS] if visited.issuperset(choice.get(REQUIRES, ()))]


def project(scene, progress, *, finished=False):
    key, frame = current(scene, progress)
    # 등록된 그림은 원본과 잠금에 남기되, 글 전용 단계에서는 소품의 공개 조건도 충족하지 않는다.
    if frame.get(PICTURE) in (TEXT_ONLY, HOLD_PICTURE):
        result = dict(lines=frame[LINES], picture=frame[PICTURE])
    else:
        result = dict(lines=frame[LINES], art=frame[ART], alt=frame[ALT])
    if finished:
        return dict(result, options=[])
    if OPTIONS not in frame:
        return dict(result, stage=READ, options=[dict(id=story_codes.ACTION_CONTINUE, label="계속")])
    choices = available(frame, set(progress.get(VISITED, ())) | {key})
    if not choices:
        raise ValueError("진행 가능한 장면 입력이 없습니다.")
    return dict(result, stage=SOLVE, prompt=frame[PROMPT],
                options=[dict(id=choice[ID], label=choice[LABEL]) for choice in choices])


def advance(scene, progress, selected: int, *, last_scene: bool) -> bool:
    """성공한 입력만 다음 마디로 보낸다. 마지막 장면은 종점의 대사와 그림을 다시 읽을 수 있다."""
    key, frame = current(scene, progress)
    visited = set(progress.get(VISITED, ())) | {key}
    if OPTIONS in frame:
        options = available(frame, visited)
        require(0 <= selected < len(options), rule_codes.INVALID_ACTION, "현재 단계의 행동을 선택하세요.")
        choice = options[selected]
        if FEEDBACK in choice:
            progress[FEEDBACK] = choice[FEEDBACK]
            return False
        target = choice[NEXT]
    else:
        require(selected == 0, rule_codes.INVALID_ACTION, "대사를 확인하세요.")
        target = frame.get(NEXT)
    if target is not None:
        require(target in scene[FRAMES], rule_codes.STORY_CHANGED, "다음 대본을 확인하세요.")
    progress.pop(FEEDBACK, None)
    for item in frame.get(GRANTS, ()):
        if item not in progress[BAG]:
            progress[BAG].append(item)
    if target is not None:
        progress[FRAME] = target
        progress[VISITED] = sorted(visited)
        return False
    progress.pop(VISITED, None)
    if not last_scene:
        progress.pop(FRAME, None)
    return True
