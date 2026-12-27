"""창고 내부 이동은 가람편 체크포인트에 보존하고 공유 필드에는 입구만 표시한다."""
import json
from app import story_codes as codes
from pathlib import Path

from app.rule_errors import require
from slime_engine.facing import DOWN, FACING_VECTORS, LEFT, RIGHT, UP, dominant_facing
from slime_engine.geometry import bounded_neighbors
from slime_engine.routes import visible_region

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
SIGHT_RADIUS = 3
BEARINGS = {UP: NORTH, DOWN: SOUTH, RIGHT: EAST, LEFT: WEST}
DIRECTIONS = {code: FACING_VECTORS[key] for key, code in BEARINGS.items()}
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
SCRIPT = json.loads(Path(__file__).with_name("depot-main.json").read_text(encoding="utf-8"))
ROUTES = {(route["scene"], route["step"]): route for route in SCRIPT["routes"]}
STAGE = SCRIPT["stage"]
CUE_FIELDS = ("op", "actor", "anchor", "direction", "focus", "path", "clip", "durationMs")


def stage_at(scene, step_id, steps):
    """직선 구간에서 현재 명령까지만 투영한다. 대사는 기존 대본의 입력 대기를 유지한다."""
    if scene != STAGE["scene"]:
        return None
    cursor = STAGE["start"]
    history = []
    visited = set()
    while cursor != STAGE["until"]:
        if cursor in visited:
            raise ValueError("미로 연출 경로 순환")
        visited.add(cursor)
        step = steps[cursor]
        history.extend(STAGE["before"].get(cursor, []))
        cue = None if step["op"] == codes.SAY else {key: step[key] for key in CUE_FIELDS if key in step}
        if cursor == step_id:
            return dict(camera=STAGE["camera"], anchors=STAGE["anchors"], paths=STAGE["paths"],
                        history=history, current=cue)
        if cue:
            history.append(cue)
        cursor = step["next"]
    return None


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
    yield from bounded_neighbors(cell, len(ROWS[0]), len(ROWS), DIRECTIONS)


def visible_cells(cell, closed, explored):
    """벽과 닫힌 문은 현재 시야를 막아도 이전에 탐색한 칸은 지도에 남는다."""
    def adjacent(origin):
        return (position for _, position in neighbors(origin))

    def opaque(position):
        x, y = position
        return position in closed or ROWS[y][x] == WALL

    visible = visible_region(cell, SIGHT_RADIUS, adjacent, opaque)
    return visible.union(map(tuple, explored))


def project(result, data, scene, step_id, steps):
    stage = stage_at(scene, step_id, steps)
    route = ROUTES.get((scene, STAGE["start"] if stage else step_id))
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
    if saved.get("hasHammer"):
        route = SCRIPT["returnWithHammer"]
    start, target, hint = route["start"], route["target"], route["hint"]
    if stage and step_id != STAGE["start"]:
        start = target
    cell = tuple(saved.get("cell", POINTS[start]))
    pickup = cell == POINTS[target] and target == HAMMER
    presenting = stage and cell == POINTS[target]
    if cell == POINTS[target] and not pickup and not presenting:
        result.update(region=dict(original_region, position=ENTRY))
        return
    closed = partitions(scene, target)
    if presenting:
        closed.discard(tuple(stage["anchors"]["entrance"]))
    visible = visible_cells(cell, closed, saved.get("explored", []))
    if presenting:
        visible.update(visible_cells(POINTS[LOADING], closed, []))
    revision = saved.get("revision", 0)
    prefix = f"{COMMAND}{revision}_"
    moves = {key: prefix + key for key, (x, y) in neighbors(cell)
             if (x, y) not in closed and ROWS[y][x] != WALL and not pickup and not presenting}
    rows = [list(row) for row in ROWS]
    if target == HAMMER:
        x, y = POINTS[HAMMER]
        rows[y][x] = HAMMER
    for x, y in closed:
        rows[y][x] = WALL
    x, y = cell
    tx, ty = POINTS[target]
    # 창고 안내는 대각선에서 행 방향을 우선한다.
    bearing = BEARINGS.get(dominant_facing(tx - x, ty - y, prefer_columns=False))
    maze = dict(instance=INSTANCE, x=x, y=y, revision=revision, target=target, hint=hint, moves=moves,
                facing=saved.get("facing", EAST), cellOpen=scene in (PURSUIT, ESCAPE),
                bearing=None if (tx, ty) in visible else bearing, partitions=sorted(closed & visible),
                rows=["".join(t if (i,j) in visible else HIDDEN for i,t in enumerate(row)) for j,row in enumerate(rows)],
                elevations=[[2 if t == WALL and (i,j) in visible else 0 for i,t in enumerate(row)]
                            for j,row in enumerate(ROWS)])
    if presenting:
        maze.update(stage=stage, facing=EAST)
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
