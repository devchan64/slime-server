"""회수분 전용 수레. DB 시각과 출발 때 확정한 통행 경로로 위치를 재구성한다."""
from collections import deque
from math import ceil

from app import rule_codes, story_journey
from app.field_movement import can_step
from app.rule_errors import require
from app.waypoints import waypoint_arrival
from slime_engine.geometry import point
from slime_engine.layout import CONNECTIONS, TARGET

HANDOVER = "CS-GARAM-SC0148"
RECEIPT = "CS-GARAM-SC0149"
NOTE, END, ARRIVE, CARGO, SHARE = "note", "end", "arrive", "cargo", "share"
PLAYBACK, COMPLETED = "garamPlayback", "completedScenes"
CART = "recoveredGrainCart"
PARTY = "partyAt"
ROUTE, DEPARTURE, ARRIVAL = "route", "departedAt", "arrivedAt"
VIEW = "view"
ORIGIN, TOWN, DESTINATION = "mill-ridge", "grainstead", "granary-flats"
# 필드 보행 기준. movementTransition.ts WALK_TILES_PER_SECOND와 동일하다.
TILES_PER_SECOND = 1.5
DIRECTIONS = ((0, 1), (1, 0), (0, -1), (-1, 0))


def path(field, start, goal):
    """실제 필드 이동 판정을 통과한 칸만 이으며 단절 시 출발을 보류한다."""
    queue = deque([start])
    previous = {start: None}
    while queue:
        cell = queue.popleft()
        if cell == goal:
            result = []
            while cell is not None:
                result.append(cell)
                cell = previous[cell]
            return result[::-1]
        x, y = cell
        for dx, dy in DIRECTIONS:
            neighbor = x + dx, y + dy
            if neighbor not in previous and can_step(
                field, dict(column=x, row=y), dict(column=x+dx, row=y+dy)
            ):
                previous[neighbor] = cell
                queue.append(neighbor)
    require(False, rule_codes.WORLD_UNAVAILABLE, "회수 식량 운송로가 끊겼습니다.")


def transport_route(fields):
    """SC0148 인수 자리에서 SC0149 곡창까지 양방향 웨이포인트를 검증한다."""
    start = (18, 9)
    route = []
    for source, target in ((ORIGIN, TOWN), (TOWN, DESTINATION)):
        field = fields.get(source)
        destination = fields.get(target)
        require(field and destination, rule_codes.WORLD_UNAVAILABLE, "운송 지도를 확인하세요.")
        gate = next((g for g in field[CONNECTIONS] if g[TARGET] == target), None)
        require(gate, rule_codes.WORLD_UNAVAILABLE, "운송 연결을 확인하세요.")
        arrival = waypoint_arrival(field[VIEW], gate, destination[VIEW])
        route.extend([source, x, y] for x, y in path(field, start, point(gate)))
        start = point(arrival)
    route.extend([DESTINATION, x, y] for x, y in path(fields[DESTINATION], start, (16, 12)))
    return route


def confirm_transport(data, scene, step, fields, now):
    """행동과 위치 검증 후 동일 트랜잭션에서 호출. False면 구저장 출발만 기록한다."""
    if scene not in (HANDOVER, RECEIPT):
        return True
    saved = data[PLAYBACK]
    if scene == HANDOVER:
        if step == NOTE or (step == END and CART not in saved):
            saved[CART] = dict(route=transport_route(fields), departedAt=now)
        return True
    if step not in (ARRIVE, CARGO, SHARE):
        return True
    if CART not in saved:
        # 확인 뒤로 넘어간 구저장의 검사를 취소하거나 과거 도착 시각을 만들지 않는다.
        if step == SHARE:
            return True
        require(HANDOVER in saved.get(COMPLETED, []) or story_journey.REVIEW in data,
                rule_codes.INVALID_STATE, "먼저 회수 식량을 현장에서 인계하세요.")
        saved[CART] = dict(route=transport_route(fields), departedAt=now)
        if step == CARGO:
            saved[CART].update(partyAt=now)
            return False
    cart = saved[CART]
    if step == ARRIVE:
        cart.update(partyAt=now)
    elif step == CARGO:
        require(PARTY in cart, rule_codes.INVALID_STATE, "일행의 곡창 도착을 확인하세요.")
        due = cart[DEPARTURE] + (len(cart[ROUTE]) - 1) / TILES_PER_SECOND
        require(now >= due, rule_codes.INVALID_STATE,
                f"회수 식량을 운송 중입니다. 약 {ceil(due-now)}초 뒤 곡창에서 확인하세요.")
        cart[ARRIVAL] = due
    else:
        require(ARRIVAL in cart, rule_codes.INVALID_STATE, "회수분 도착을 먼저 확인하세요.")
        cart.update(distributedAt=now)
    return True
