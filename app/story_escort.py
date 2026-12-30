"""가람편의 호송 귀환은 서버에 등록한 출발·도착 쌍만 사용한다."""
from app import rule_codes
from app.rule_errors import require
from app.story_engine.runtime import owns_story, validate_request
from app.domain.story_regions import GARAM

SCENE = "CS-GARAM-SC0251"
STEP = "return"
PLAYBACK = "garamPlayback"
SCENE_ID = "sceneId"
STEP_ID = "stepId"
LAST_MAP = "lastMapId"
DESTINATION = "windknot"
ORIGIN = dict(mapId="crystal-cut", column=15, row=16)
ARRIVAL = dict(column=18, row=10)
ACTION = "action"


def project(result: dict, data: dict) -> None:
    """이미 도시에 도착한 구판 저장은 기존 인수 위치에서 이어간다."""
    if result[SCENE_ID] != SCENE or result[STEP_ID] != STEP or data.get(LAST_MAP) == DESTINATION:
        return
    result.update(region=dict(position=ORIGIN.copy()),
                  label="호송대와 바람매듭 인수 지점으로 이동",
                  objective="부상자와 자료, 에드란을 호송한다. 도착지 · 바람매듭 (18, 10)")


def requested(data: dict, body, view) -> bool:
    """유효한 현재 단계만 채널 잠금 대상으로 추가한다. 출발 위치는 act에서 재검사한다."""
    if (body.action != STEP or (data.get(PLAYBACK) or {}).get(SCENE_ID) != SCENE
            or not owns_story(data, GARAM) or data.get(LAST_MAP) == DESTINATION):
        return False
    step = view(data)
    validate_request(step, body)
    require(step.get(STEP_ID) == STEP and step.get(ACTION) == STEP,
            rule_codes.INVALID_ACTION, "호송 출발 단계를 확인하세요.")
    return True
