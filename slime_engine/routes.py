"""직사각 격자에서 한 출발점의 최단 경로를 여러 번 조회한다."""

from collections import deque
from heapq import heappop, heappush

from .geometry import BLOCKED, COLUMN, COLUMNS, ROW, ROWS, point

NEIGHBORS = ((0, -1), (-1, 0), (1, 0), (0, 1))


def make_route_finder(start, surface, *, max_steps=None, can_step=None):
    """도달 불가 시 None, 출발점과 같으면 빈 목록을 반환한다. 출발 칸은 경로에서 제외한다."""
    columns, rows = surface[COLUMNS], surface[ROWS]
    if max_steps is not None and (type(max_steps) is not int or max_steps < 0):
        raise ValueError("최대 이동 횟수는 음수가 아닌 정수여야 합니다.")

    def key(point):
        column, row = point[COLUMN], point[ROW]
        if type(column) is not int or type(row) is not int:
            raise ValueError("격자 좌표는 정수여야 합니다.")
        return column, row

    blocked = {key(point) for point in surface.get(BLOCKED, [])}

    def walkable(cell):
        return 0 <= cell[0] < columns and 0 <= cell[1] < rows and cell not in blocked

    start_key = key(start)
    if not walkable(start_key):
        raise ValueError("출발점은 통행 가능한 칸이어야 합니다.")
    queue = deque([(start_key, 0)])
    parents = {start_key: None}

    def route_to(goal):
        goal_key = key(goal)
        if not walkable(goal_key):
            return None
        while goal_key not in parents and queue:
            current, steps = queue.popleft()
            if max_steps is not None and steps >= max_steps:
                continue
            # 한 칸의 이웃을 모두 등록해야 다음 목적지 조회 순서가 경로에 영향을 주지 않는다.
            for dc, dr in NEIGHBORS:
                target = current[0] + dc, current[1] + dr
                if target in parents or not walkable(target):
                    continue
                if can_step is not None and not can_step(
                    dict(column=current[0], row=current[1]), dict(column=target[0], row=target[1])
                ):
                    continue
                parents[target] = current
                queue.append((target, steps + 1))
        if goal_key not in parents:
            return None
        route = []
        cursor = goal_key
        while cursor != start_key:
            route.append(dict(column=cursor[0], row=cursor[1]))
            cursor = parents[cursor]
        route.reverse()
        return route

    return route_to


def weighted_routes(start: dict, step_cost, *, limit=None):
    """누적 비용·걸음 수·행·열·경로 순으로 후보를 반환한다.

    step_cost는 통행 불가면 None, 가능하면 음수가 아닌 정수 비용을 준다.
    호출자가 유한한 맵 경계를 검사한다. 더 짧은 경로는 비싸더라도 남은
    걸음 수가 다르므로 다시 방문한다. 출발 칸은 빈 경로로 한 번 반환한다.
    """
    x, y = point(start)
    queue = [(0, 0, y, x, ())]
    fewest_steps = {}
    while queue:
        total, steps, y, x, path = heappop(queue)
        if fewest_steps.get((x, y), steps + 1) <= steps:
            continue
        fewest_steps[x, y] = steps
        position = dict(column=x, row=y)
        yield total, position, path
        if limit is not None and steps >= limit:
            continue
        for dx, dy in NEIGHBORS:
            col, row = x + dx, y + dy
            cost = step_cost(position, dict(column=col, row=row))
            if cost is not None:
                heappush(queue, (total + cost, steps + 1, row, col, path + ((col, row),)))
