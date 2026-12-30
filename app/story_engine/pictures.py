"""장면 삽화가 없는 대본과 기본 그림을 상속하는 대본을 구분한다."""

TEXT_ONLY = "text-only"
HOLD_PICTURE = "hold"
SCENE_IMAGE = "scene"
PICTURE = "picture"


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
    turn = dict(speaker=actor, line=line["text"])
    key = line.get(PICTURE)
    if key == TEXT_ONLY:
        return dict(turn, textOnly=True)
    turn.update(speakerPortrait=portrait(actor))
    if key in pictures:
        image = pictures[key]
        turn.update(propImage=dict(url=image_url(image["asset"]), alt=image["alt"], kind=SCENE_IMAGE))
    return turn
