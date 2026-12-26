"""전투 지형과 비용을 고정하고 경로 미리보기와 실제 AP 정산을 분리한다."""
from app import rule_codes
from functools import lru_cache
from operator import itemgetter
from app.domain.battle_footprint import ID, POSITION, UNITS, SIZE_RANK as SIZE_RANK, footprint, size_rank
from slime_engine.costs import (
    BASIS_POINTS as SCALE, BASE_COST, CHANCE, EXTRA_COST, forecast_path, forecast_step, roll_extra_cost,
)
from slime_engine.routes import best_approach, first_arrivals, path_cells, weighted_routes
from slime_engine.simulation import movement_roll
from slime_engine.terrain import (
    BRIDGES, ELEVATION, ELEVATIONS, contains, enumerate_bridge_cells, grid_height, is_bridge_span,
    permits_bridge_edge, permits_elevation_change,
)
from app.domain.field_terrain import HEIGHT_MOVEMENT, MOVEMENT_VERSION, ROAD, TERRAIN
from secrets import token_hex

import yaml

from app.content_release import collect
from slime_engine.battlefield import terrain_cells
from slime_engine.spawn import SPAWNS, find_placement
from slime_engine.geometry import BLOCKED, END, START, cardinal_step, point
from app.rule_errors import require
from slime_engine.facing import movement_facings


# 필드와 전투에서 r, e 코드의 의미가 다르다.
CODES = dict(g="grass", d="dew", f="flowers", p=ROAD, r="boulder", t="wall", w="water",
             a="ash", b="boulder", v="gravel", l="leaf-litter", m="moss", u="mud", c="paving",
             e="reed-bed", s="stone", y="wall", x="wall", h="shallow-water", q="deep-water",
             k="cactus", R="dry-soil-branches", A="wind-swept-grass", B="upland-grass-earth",
             C="upland-rock-grass", D="golden-grain-field", E="tilled-furrows", F="farm-embankment",
             G="fallen-orchard-fruit", H="dirt-road", I="stone-road", J="fractured-bedrock",
             K="angular-quarry-scree")
SEED = "seed"
COUNTER = "counter"
AP_COSTS = "apCosts"
TILES = "tiles"
AP = "ap"
BATTLEFIELD = "battlefield"
MOVEMENT_RANDOM = "movementRandom"
SIDE = "side"
ALLY = "ally"
SPAWN_SUFFIX = "Spawns"


@lru_cache(maxsize=1)
def costs():
    raw = yaml.safe_load(collect()["ledger/movement/terrain-costs.yaml"])["data"]
    rows = {row["tileId"]: row["ap"] for row in raw["rows"]}
    if raw["rollTarget"] != "destination_tile" or not set(CODES.values()) <= rows.keys():
        raise ValueError("전투 지형 이동 비용을 확인하세요.")
    for row in rows.values():
        if row is not None and (row[BASE_COST] != 1 or not 0 <= row[CHANCE] <= SCALE
                                or row[EXTRA_COST] < 0):
            raise ValueError("지원하지 않는 전투 이동 비용입니다.")
    return raw["version"], rows


def surface(raw: dict) -> dict:
    """전장 사본의 상판에만 도로와 고도를 덮어쓴다. 인접한 양 끝만 있는 과거 교량도 유지한다."""
    version, rows = costs()
    tiles = [[CODES[code] for code in line] for line in raw[TERRAIN]]
    heights = [[int(value) for value in line] for line in raw[ELEVATIONS]]
    bridges = []
    for bridge in raw.get(BRIDGES, []):
        if not is_bridge_span(point(bridge[START]), point(bridge[END]), require_deck=False):
            raise ValueError("교량의 시작점과 끝점을 확인하세요.")
        cells = enumerate_bridge_cells(bridge)
        bridges.append(cells)
        for cell in cells[1:-1]:
            column, row = point(cell)
            tiles[row][column] = ROAD
            heights[row][column] = bridge[ELEVATION]
    blocked = [
        dict(column=column, row=row)
        for column, row, tile in terrain_cells(tiles)
        if rows[tile] is None
    ]
    return dict(tiles=tiles, bridges=bridges, elevations=heights, blocked=blocked, costVersion=version,
                apCosts={tile: rows[tile] for line in tiles for tile in line})


def initialize_movement(battle):
    if AP_COSTS in battle[BATTLEFIELD]:
        battle[MOVEMENT_RANDOM] = dict(seed=token_hex(32), counter=0)
        battle["apRecoveryPolicyVersion"] = 2


def can_step(board: dict, start: dict, end: dict) -> bool:
    if cardinal_step(start, end) is None or not contains(board, end):
        return False
    for cells in board.get(BRIDGES, []):
        if not permits_bridge_edge(start, end, cells):
            return False
    # 저장 전투는 버전이 없으면 높이차, 명시된 다른 버전은 경사로를 사용한다.
    version = board.get(MOVEMENT_VERSION, HEIGHT_MOVEMENT)
    return permits_elevation_change(
        board, start, end, height_at=grid_height,
        use_ramps=version != HEIGHT_MOVEMENT, coordinates_only=False,
    )


def occupied(battle, actor):
    board = battle[BATTLEFIELD]
    cells = {point(p) for p in board[BLOCKED]}
    for unit in battle[UNITS]:
        if unit["id"] != actor["id"] and unit["hp"]:
            cells.update(footprint(unit, unit[POSITION], board))
    return cells


def cost_at(board, pos):
    x, y = point(pos)
    return board[AP_COSTS][board[TILES][y][x]]


def routes(battle, actor, *, limit=None, conservative=False):
    """누적 비용, 걸음 수, 행·열 순서로 경로를 생성한다."""
    board = battle[BATTLEFIELD]
    blocked = occupied(battle, actor)

    def step_cost(origin, destination):
        if not can_step(board, origin, destination) or footprint(actor, destination, board) & blocked:
            return None
        if AP_COSTS not in board:
            return SCALE
        forecast = forecast_step(cost_at(board, destination))
        # 보수적 경로는 최악의 비용을 확보한다. 두 값은 같은 배율의 정수다.
        return forecast.maximum * SCALE if conservative else forecast.weighted

    yield from weighted_routes(actor[POSITION], step_cost, limit=limit)


def approach(battle, actor, targets, ranges):
    """아군은 최대 비용으로 경로를 평가하고 같은 비용에서는 대상 ID가 작은 쪽을 택한다."""
    candidates = routes(battle, actor, conservative=actor[SIDE] == ALLY)
    return best_approach(candidates, targets, ranges, position=itemgetter(POSITION), priority=itemgetter(ID))


def movement_paths(battle, actor):
    """현재 행동에서 이동 가능한 목적지를 경로와 함께 한 번씩 반환한다."""
    limit = actor.get(AP, 1) if MOVEMENT_RANDOM in battle else 1
    return first_arrivals(routes(battle, actor, limit=limit))


def path_to(battle, actor, dest):
    for _, position, path in movement_paths(battle, actor):
        if position == dest:
            return path_cells(path)
    return []


def draw(state):
    value, state[COUNTER] = movement_roll(state[SEED], state[COUNTER], SCALE)
    return value


def move(battle, actor, dest):
    path = path_to(battle, actor, dest)
    require(path, rule_codes.UNREACHABLE, "이동할 수 없는 칸입니다.")
    board = battle[BATTLEFIELD]
    origin = dict(actor[POSITION])
    traversed = []
    charges = []
    for cell in path:
        if AP in actor:
            if actor[AP] < 1:
                break
            cost = 1
            if MOVEMENT_RANDOM in battle:
                _, extra = roll_extra_cost(cost_at(board, cell), lambda: draw(battle[MOVEMENT_RANDOM]))
                cost += extra
            actor[AP] -= cost
            charges.append(dict(position=cell, cost=cost, balanceAfter=actor[AP]))
        traversed.append(cell.copy())
        actor[POSITION] = cell
        if actor.get("protectingId") or actor.get("protectedById"):
            from app.guard_links import release_broken_links
            release_broken_links(battle)
    if MOVEMENT_RANDOM in battle and actor is battle[UNITS][battle.get("actorIndex",0)]:
        battle["lastMovement"] = dict(turnId=battle["turnId"], unitId=actor["id"], requestedPosition=dest,
                                      movementStopped=actor[POSITION] != dest, movementCharges=charges)

    # AP 소진으로 중단되면 미리보기의 남은 칸을 연출에 포함하지 않는다.
    if not traversed:
        return None
    facings = movement_facings(origin, traversed)
    actor["facing"] = facings[-1]
    return dict(origin=origin, path=traversed, pathFacings=facings,
                position=traversed[-1], facing=facings[-1], movementStopped=actor[POSITION] != dest)


def fit_spawns(battle):
    """큰 체급부터 기존 위치를 우선한다. 전원 배치가 가능할 때만 전투 상태에 반영한다."""
    board = battle[BATTLEFIELD]
    if MOVEMENT_RANDOM not in battle:
        return
    units = sorted(battle[UNITS], key=size_rank, reverse=True)
    blocked = {point(cell) for cell in board[BLOCKED]}

    def candidates(unit):
        side = unit[SIDE]
        # 이전 저장본의 별도 진영 키는 기존 접미사 규칙으로 읽는다.
        spawn_key = SPAWNS[side] if side in SPAWNS else side + SPAWN_SUFFIX
        starts = board[spawn_key]
        return [unit[POSITION], *starts]

    positions = find_placement(units, blocked, candidates, lambda unit, pos: footprint(unit, pos, board))
    require(positions is not None, rule_codes.PARTY_FORMATION_INVALID, "체급에 맞는 시작 칸이 부족합니다.")
    for unit, position in zip(units, positions):
        unit[POSITION] = position


def preview_paths(battle, actor):
    """비용 미리보기는 남은 AP가 명시된 유닛만 지원한다."""
    return first_arrivals(routes(battle, actor, limit=actor[AP]))


def preview(battle, actor, *, arrivals=None):
    """독립 호출은 전달된 AP 한도를 사용한다. 화면 조립 중에는 이미 탐색한 결과를 재사용한다."""
    board = battle[BATTLEFIELD]
    if arrivals is None:
        arrivals = preview_paths(battle, actor)
    result = []
    for _, pos, path in arrivals:
        rules = (board[AP_COSTS][board[TILES][y][x]] for x, y in path)
        forecast = forecast_path(rules)
        result.append(dict(
            position=pos,
            minimumApCost=forecast.minimum,
            maximumApCost=forecast.maximum,
            expectedApCost=forecast.weighted / SCALE,
        ))
    return result
