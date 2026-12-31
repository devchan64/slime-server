"""장면 삽화가 없는 대본과 기본 그림을 상속하는 대본을 구분한다."""

TEXT_ONLY = "text-only"
HOLD_PICTURE = "hold"
SCENE_IMAGE = "scene"
PICTURE = "picture"
HELD_PICTURE = "heldPicture"


# 발화 번호는 조건으로 걸러내기 전 원문 기준이다.
CUES = "pictureCues"
START_LINE = "startLine"
CHOICE = "choice"
OUTCOME = "outcome"
CAPTURES = "captures"


def stage_picture(directive, saved):
    """유지 지시는 실제로 지나온 단계의 참조만 읽는다. 조회로는 저장을 갱신하지 않는다."""
    return saved.get(HELD_PICTURE) if directive == HOLD_PICTURE else directive


def enter_picture(saved, directive, previous):
    """입력이 확정된 뒤에만 호출한다. 연속 유지 구간에서는 최초 참조를 이어 쓴다."""
    if directive == HOLD_PICTURE:
        saved[HELD_PICTURE] = stage_picture(previous, saved)
    else:
        saved.pop(HELD_PICTURE, None)


def stage_display(directive, image):
    """공용 화면 응답에서 글 전용과 그림 미지정을 구별한다."""
    if directive == TEXT_ONLY:
        return dict(textOnly=True)
    return dict(illustration=image) if image else {}


def apply_picture(target, directive, image):
    """발화별 지시가 없으면 단계 기본값을 상속하도록 두 필드 모두 생략한다."""
    if directive == TEXT_ONLY:
        target.update(textOnly=True)
    elif image:
        target.update(propImage=dict(image, kind=SCENE_IMAGE))
    return target


def referenced_pictures(bindings):
    """표시 지시는 에셋 잠금 대상에서 제외하고 알 수 없는 ID는 검증에 남긴다."""
    keys = set(bindings.get("illustrations", {}).get("screens", {}).values())
    keys.discard(HOLD_PICTURE)
    for lines in bindings.get("narration", {}).values():
        if isinstance(lines, list):
            keys.update(line[PICTURE] for line in lines if PICTURE in line)
    keys.discard(TEXT_ONLY)
    return keys


def reading_turn(line, pictures, portrait, image_url):
    """개별 그림이 없으면 재생기가 단계의 표시 방식을 이어받는다."""
    actor = line["actor"]
    turn = dict(speaker=actor, line=line["text"], speakerPortrait=portrait(actor))
    key = line.get(PICTURE)
    image = pictures.get(key)
    display = dict(url=image_url(image["asset"]), alt=image["alt"]) if image else None
    return apply_picture(turn, key, display)


def selected_cue(scene, choices, captures, outcome):
    """현재 경로에서 공개할 그림 하나를 고른다. 모호한 연결은 다른 경로로 대체하지 않는다."""
    matches = []
    for cue in scene.get(CUES, ()):
        if CHOICE in cue and cue[CHOICE] not in choices:
            continue
        if CAPTURES in cue and cue[CAPTURES] != captures:
            continue
        if OUTCOME in cue and cue[OUTCOME] != outcome:
            continue
        matches.append(cue)
    if len(matches) > 1:
        raise ValueError("동일한 경로에 여러 장면 삽화가 지정되었습니다.")
    return matches[0] if matches else None
