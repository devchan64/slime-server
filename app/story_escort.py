"""가람편의 호송 귀환은 서버에 등록한 출발·도착 쌍만 사용한다."""
from dataclasses import dataclass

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


CONFIRM = "CONFIRM"
END = "end"
OBJECTIVE = "objective"
QUARRY = "broken-quarry"


@dataclass(frozen=True)
class Escort:
    origin: dict
    destination: str
    arrival: dict
    town: bool
    action: str
    notice: str


ROUTES = {
    (SCENE, STEP): Escort(ORIGIN, DESTINATION, ARRIVAL, True, STEP,
                          "부상자와 자료, 에드란을 호송한다. 도착지 · 바람매듭 (18, 10)"),
    ("CS-GARAM-SC0274", END): Escort(
        dict(mapId=QUARRY, column=14, row=14), "jaeul", dict(column=8, row=10), True, CONFIRM,
        "다음 장면으로 넘어가면 일행과 재울 지도 보관실로 돌아갑니다. 이동 비용 0 FP"),
    ("CS-GARAM-SC0278", END): Escort(
        dict(mapId="jaeul-road", column=22, row=12), QUARRY, dict(column=18, row=23), False, CONFIRM,
        "다음 장면으로 넘어가면 일행과 깨진 채석장 폐허 입구로 이동합니다. 이동 비용 0 FP"),
}


def current_route(step: dict, data: dict) -> Escort | None:
    """이미 목적지에 있는 저장에서는 채널을 다시 옮기지 않는다."""
    route = ROUTES.get((step[SCENE_ID], step[STEP_ID]))
    if route and data.get(LAST_MAP) != route.destination:
        return route
    return None


def project(result: dict, data: dict) -> None:
    route = current_route(result, data)
    if not route:
        return
    result.update(region=dict(position=route.origin.copy()))
    if route.action == STEP:
        result.update(label="호송대와 바람매듭 인수 지점으로 이동", objective=route.notice)
    else:
        result[OBJECTIVE] = " · ".join(filter(None, (result.get(OBJECTIVE), route.notice)))


def requested(data: dict, body, view) -> Escort | None:
    """현재 대본과 요청 ID를 대조한다. 출발 위치는 채널 잠금 후 act에서 재검사한다."""
    scene = (data.get(PLAYBACK) or {}).get(SCENE_ID)
    if not owns_story(data, GARAM) or not any(
        key[0] == scene and route.action == body.action for key, route in ROUTES.items()
    ):
        return None
    step = view(data)
    route = current_route(step, data)
    if not route:
        if scene == SCENE and data.get(LAST_MAP) != DESTINATION:
            validate_request(step, body)
            require(False, rule_codes.INVALID_ACTION, "호송 출발 단계를 확인하세요.")
        return None
    validate_request(step, body)
    require(step.get(ACTION) == body.action == route.action,
            rule_codes.INVALID_ACTION, "호송 출발 단계를 확인하세요.")
    return route
