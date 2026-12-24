"""직사각 격자에서 한 출발점의 최단 경로를 여러 번 조회한다."""
from collections import deque


def make_route_finder(start, surface, *, max_steps=None, can_step=None):
    """도달 불가 시 None, 출발점과 같으면 빈 목록을 반환한다. 출발 칸은 경로에서 제외한다."""
    columns, rows = surface['columns'], surface['rows']
    if max_steps is not None and (type(max_steps) is not int or max_steps < 0):
        raise ValueError('최대 이동 횟수는 음수가 아닌 정수여야 합니다.')

    def key(point):
        column, row = point['column'], point['row']
        if type(column) is not int or type(row) is not int:
            raise ValueError('격자 좌표는 정수여야 합니다.')
        return column, row

    blocked = {key(point) for point in surface.get('blocked', [])}

    def walkable(cell):
        return 0 <= cell[0] < columns and 0 <= cell[1] < rows and cell not in blocked

    start_key = key(start)
    if not walkable(start_key):
        raise ValueError('출발점은 통행 가능한 칸이어야 합니다.')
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
            for dc, dr in ((0, -1), (-1, 0), (1, 0), (0, 1)):
                target = current[0] + dc, current[1] + dr
                if target in parents or not walkable(target):
                    continue
                if can_step is not None and not can_step(
                        dict(column=current[0], row=current[1]), dict(column=target[0], row=target[1])):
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
