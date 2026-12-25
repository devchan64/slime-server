"""창고 내부 이동은 가람편 체크포인트에 보존하고 공유 필드에는 입구만 표시한다."""
from app.rule_errors import require

PLAYBACK = "garamPlayback"
MAZE = "eventMaze"
INVALID_MOVE = "INVALID_MAZE_ACTION"
ENTRY = dict(mapId="meadow", column=23, row=15)
WALL, HIDDEN, HAMMER, CELL = "#", "?", "H", "C"
NORTH, SOUTH, EAST, WEST = "N", "S", "E", "W"
LOADING, EXIT = "A", "E"
INSTANCE = "DEPOT"
ESCAPE_INSPECT = "step-02"
ENTRY_CELL = {key: ENTRY[key] for key in ("column", "row")}
DIRECTIONS = {NORTH: (0, -1), SOUTH: (0, 1), EAST: (1, 0), WEST: (-1, 0)}
ROWS = (
    "#############",
    "#...#I.G.A..#",
    "#.#.#.#.#.#.#",
    "S.#...#C.B..E",
    "#.###.#.#####",
    "#.....#...###",
    "#############",
)
POINTS = {tile: (x, y) for y, row in enumerate(ROWS) for x, tile in enumerate(row) if tile.isalpha()}
POINTS[HAMMER] = (3, 1)
GUARD, RESCUE, PURSUIT, ESCAPE = (f"CS-GARAM-SC{i:04d}" for i in range(9, 13))
OPEN_CELL = "step-04"
# 연출과 분기 선택에 따라 sequence가 달라지므로 발행된 대본 단계 ID로 연결한다.
ROUTES = {
    (GUARD, "step-03"): ("S", "I", "등불이 비치는 심문실 문틈으로 접근한다."),
    (GUARD, "step-09"): ("I", "G", "적재문으로 향하는 통로의 경비에게 접근한다."),
    (GUARD, "step-10"): ("G", LOADING, "앞수레를 따라 동쪽 적재문으로 간다."),
    (RESCUE, "step-01"): (LOADING, CELL, "두드리는 소리를 따라 감금실로 간다."),
    (RESCUE, OPEN_CELL): (CELL, HAMMER, "심문실 서쪽 수리대 옆에서 큰 망치를 찾는다."),
    (PURSUIT, "step-01"): (CELL, "B", "중앙 통로에서 추격조를 막는다."),
    (PURSUIT, "step-05"): ("B", CELL, "감금실로 돌아가 다친 사람을 확인한다."),
    (ESCAPE, "step-01"): (CELL, "I", "심문실 문고리에 걸린 갈색 가죽 조각을 살핀다."),
    (ESCAPE, "step-04"): ("I", CELL, "감금실 앞에서 기다리는 사람에게 돌아간다."),
    (ESCAPE, "step-07"): (CELL, EXIT, "부상자를 부축해 안뜰 건너 옆문으로 나간다."),
}
RETURN_ROUTE = (HAMMER, CELL, "큰 망치를 들고 감금실로 돌아간다.")
COMMAND = "MAZE_DEPOT_"
TAKE = "TAKE"


def partitions(scene, target):
    closed = set()
    if scene == GUARD:
        closed.add((7, 2))
        if target != LOADING:
            closed.add((8, 1))
    if scene in (GUARD, RESCUE):
        closed.update(((8, 3), (8, 5), (9, 2)))
    if target != EXIT:
        closed.add(POINTS[EXIT])
    return closed


def neighbors(cell):
    x, y = cell
    for direction, (dx, dy) in DIRECTIONS.items():
        if 0 <= x + dx < len(ROWS[0]) and 0 <= y + dy < len(ROWS):
            yield direction, (x + dx, y + dy)


def visible_cells(cell, closed, explored):
    visible = {cell}
    frontier = {cell}
    for _ in range(3):
        adjacent = {pos for origin in frontier for _, pos in neighbors(origin)}
        frontier = {(x, y) for x, y in adjacent - visible - closed if ROWS[y][x] != WALL}
        visible = visible | adjacent
    return visible.union(map(tuple, explored))


def project(result, data, scene, step_id):
    route = ROUTES.get((scene, step_id))
    if not route:
        # 나침반 조사도 창고 내부에서 진행한다.
        if scene == ESCAPE and step_id == ESCAPE_INSPECT:
            result.update(region=dict(position=ENTRY))
        return
    original_region = result.get("region") or {}
    result.update(region=dict(position=ENTRY, label="운송 창고 입구로 복귀"))
    result.pop("fieldStage", None)
    if data.get("lastMapId") != ENTRY["mapId"] or data.get("position") != ENTRY_CELL:
        return
    saved = data[PLAYBACK].get(MAZE, {})
    start, target, hint = RETURN_ROUTE if saved.get("hasHammer") else route
    cell = tuple(saved.get("cell", POINTS[start]))
    pickup = cell == POINTS[target] and target == HAMMER
    if cell == POINTS[target] and not pickup:
        result.update(region=dict(original_region, position=ENTRY))
        return
    closed = partitions(scene, target)
    visible = visible_cells(cell, closed, saved.get("explored", []))
    revision = saved.get("revision", 0)
    prefix = f"{COMMAND}{revision}_"
    moves = {key: prefix + key for key, (x, y) in neighbors(cell)
             if (x, y) not in closed and ROWS[y][x] != WALL and not pickup}
    rows = [list(row) for row in ROWS]
    if target == HAMMER:
        x, y = POINTS[HAMMER]
        rows[y][x] = HAMMER
    for x, y in closed:
        rows[y][x] = WALL
    x, y = cell
    tx, ty = POINTS[target]
    bearing = (EAST if tx > x else WEST) if abs(tx - x) > abs(ty - y) else (SOUTH if ty > y else NORTH)
    maze = dict(instance=INSTANCE, x=x, y=y, revision=revision, target=target, hint=hint, moves=moves,
                facing=saved.get("facing", EAST), cellOpen=scene in (PURSUIT, ESCAPE),
                bearing=None if (tx, ty) in visible else bearing, partitions=sorted(closed & visible),
                rows=["".join(t if (i,j) in visible else HIDDEN for i,t in enumerate(row)) for j,row in enumerate(rows)],
                elevations=[[2 if t == WALL and (i,j) in visible else 0 for i,t in enumerate(row)]
                            for j,row in enumerate(ROWS)])
    if pickup:
        maze.update(pickupAction=prefix + TAKE, hint="상자에 기대 놓은 큰 망치를 발견했다.")
    result.update(eventMaze=maze)


def move(data, maze, action):
    """표시한 리비전의 이동이나 줍기만 수락한다. 대본 단계는 도착 후 별도 명령으로 진행한다."""
    direction = next((key for key, command in maze["moves"].items() if command == action), None)
    require(direction or (action and action == maze.get("pickupAction")), INVALID_MOVE, "표시된 미로 목표를 먼저 완료하세요.")
    x, y = maze["x"], maze["y"]
    saved = data[PLAYBACK].setdefault(MAZE, {})
    if direction:
        dx, dy = DIRECTIONS[direction]
        saved.update(cell=[x + dx, y + dy], facing=direction)
    else:
        saved.update(hasHammer=True)
    saved.update(revision=maze["revision"] + 1,
                 explored=[[i,j] for j,row in enumerate(maze["rows"]) for i,t in enumerate(row) if t != HIDDEN])
