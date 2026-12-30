"""개별 조사 위치가 명시된 단계에서만 다음 방문지를 저장한다."""
from app.story_engine.runtime import POSITION

POSITIONS = "positions"
SITE_PREFIX = "inspection-"
VISIT = "inspectionVisit"
TARGETS = "targets"
REGION = "region"
LABEL = "label"
TARGET_ID = "id"
OBJECTIVE = "objective"


def inspection_sites(step, bindings):
    """일부 위치만 등록된 경우에도 원격 단서 획득으로 우회되지 않도록 막는다."""
    positions = bindings.get(POSITIONS, {})
    targets = step[TARGETS]
    if not any(SITE_PREFIX + target in positions for target in targets):
        return {}
    return {target: positions[SITE_PREFIX + target] for target in targets}


def project_visit(result, saved, sites, findings):
    """구판 저장은 기존 조사 접점에서 재개한다. 이미 확인한 단서는 다시 요구하지 않는다."""
    if not sites:
        return
    selected = saved.get(VISIT)
    origin = result[REGION][POSITION]
    destination = sites.get(selected, origin)
    result[REGION] = {POSITION: destination}
    for target in result[TARGETS]:
        key = target[TARGET_ID]
        if key in findings:
            continue
        if key == selected:
            result[OBJECTIVE] = f"{target[LABEL]} 조사"
        if sites[key] != destination:
            target[LABEL] = f"{target[LABEL]} · 위치 확인"


def select_visit(saved, sites, action, position):
    """다른 지점 선택 시 목적지만 갱신한다. 실제 도착 검사는 호출부의 require_region이 담당한다."""
    if not sites:
        return False
    destination = sites[action]
    saved[VISIT] = action
    return destination != position
