"""전투 지형과 비용을 고정하고 경로 미리보기와 실제 AP 정산을 분리한다."""
from app import rule_codes
from functools import lru_cache
from app.domain.battle_footprint import POSITION, UNITS, SIZE_RANK as SIZE_RANK, footprint, size_rank
from slime_engine.routes import weighted_routes
from slime_engine.simulation import movement_roll
from slime_engine.terrain import (
    BRIDGES, ELEVATIONS, RAMPS, connects_ramp, contains, enumerate_bridge_cells, permits_bridge_edge,
)
from app.domain.field_terrain import HEIGHT_MOVEMENT, MOVEMENT_VERSION
from secrets import token_hex

import yaml

from app.content_release import collect
from slime_engine.spawn import find_placement
from slime_engine.geometry import BLOCKED, cardinal_step, distance, point
from app.rule_errors import require
from slime_engine.facing import movement_facings


# 필드와 전투에서 r, e 코드의 의미가 다르다.
CODES = dict(g="grass", d="dew", f="flowers", p="road", r="boulder", t="wall", w="water",
             a="ash", b="boulder", v="gravel", l="leaf-litter", m="moss", u="mud", c="paving",
             e="reed-bed", s="stone", y="wall", x="wall", h="shallow-water", q="deep-water",
             k="cactus", R="dry-soil-branches", A="wind-swept-grass", B="upland-grass-earth",
             C="upland-rock-grass", D="golden-grain-field", E="tilled-furrows", F="farm-embankment",
             G="fallen-orchard-fruit", H="dirt-road", I="stone-road", J="fractured-bedrock",
             K="angular-quarry-scree")
SCALE = 10000
SEED = "seed"
COUNTER = "counter"
AP_COSTS = "apCosts"
CHANCE = "extraChanceBasisPoints"
BASE_COST = "baseCost"
EXTRA_COST = "extraCost"
BATTLEFIELD = "battlefield"
MOVEMENT_RANDOM = "movementRandom"
SIDE = "side"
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


def surface(raw):
    version, rows = costs()
    tiles = [[CODES[code] for code in line] for line in raw["terrain"]]
    heights = [[int(v) for v in line] for line in raw[ELEVATIONS]]
    bridges = []
    for bridge in raw.get(BRIDGES, []):
        x, y = point(bridge["start"])
        a, b = point(bridge["end"])
        if (x == a) == (y == b):
            raise ValueError("교량의 시작점과 끝점을 확인하세요.")
        cells = enumerate_bridge_cells(bridge)
        bridges.append(cells)
        for cell in cells[1:-1]:
            col, row = point(cell)
            tiles[row][col] = "road"
            heights[row][col] = bridge["elevation"]
    blocked = [dict(column=x, row=y) for y,line in enumerate(tiles) for x,t in enumerate(line)
               if rows[t] is None]
    return dict(tiles=tiles, bridges=bridges, elevations=heights, blocked=blocked, costVersion=version,
                apCosts={tile: rows[tile] for line in tiles for tile in line})


def initialize_movement(battle):
    if AP_COSTS in battle[BATTLEFIELD]:
        battle[MOVEMENT_RANDOM] = dict(seed=token_hex(32), counter=0)
        battle["apRecoveryPolicyVersion"] = 2


def can_step(board, start, end):
    if cardinal_step(start, end) is None or not contains(board, end):
        return False
    for cells in board.get(BRIDGES, []):
        if not permits_bridge_edge(start, end, cells):
            return False
    x, y = point(start)
    a, b = point(end)
    diff = abs(board[ELEVATIONS][y][x] - board[ELEVATIONS][b][a])
    # 저장 전투는 버전이 없으면 높이차, 명시된 다른 버전은 경사로를 사용한다.
    if board.get(MOVEMENT_VERSION, HEIGHT_MOVEMENT) == HEIGHT_MOVEMENT:
        return diff <= 1
    return not diff or connects_ramp(start, end, board.get(RAMPS, []), coordinates_only=False)


def occupied(battle, actor):
    board = battle[BATTLEFIELD]
    cells = {point(p) for p in board[BLOCKED]}
    for unit in battle[UNITS]:
        if unit["id"] != actor["id"] and unit["hp"]:
            cells.update(footprint(unit, unit[POSITION], board))
    return cells


def cost_at(board, pos):
    x, y = point(pos)
    return board[AP_COSTS][board["tiles"][y][x]]


def routes(battle, actor, *, limit=None, conservative=False):
    """누적 비용, 걸음 수, 행·열 순서로 경로를 생성한다."""
    board = battle[BATTLEFIELD]
    blocked = occupied(battle, actor)

    def step_cost(origin, destination):
        if not can_step(board, origin, destination) or footprint(actor, destination, board) & blocked:
            return None
        if AP_COSTS not in board:
            return SCALE
        rule = cost_at(board, destination)
        chance = rule[CHANCE]
        # 아군의 보수적 경로는 추가 비용이 발생할 수 있으면 전액을 확보한다.
        factor = SCALE if conservative and chance else chance
        return SCALE * rule[BASE_COST] + factor * rule[EXTRA_COST]

    yield from weighted_routes(actor[POSITION], step_cost, limit=limit)


def approach(battle, actor, targets, ranges):
    best = None
    for total, pos, path in routes(battle,actor,conservative=actor[SIDE]=="ally"):
        if best and total > best[0]:
            break
        for target in targets:
            steps = distance(point(pos),point(target[POSITION]))
            if any(lo <= steps <= hi for lo,hi in ranges):
                if best is None or target["id"] < best[1]:
                    first = dict(column=path[0][0],row=path[0][1]) if path else None
                    best = total,target["id"],first,target
    return best


def path_to(battle, actor, dest):
    limit = actor.get("ap",1) if MOVEMENT_RANDOM in battle else 1
    for _, pos, path in routes(battle,actor,limit=limit):
        if pos == dest and path:
            return [dict(column=x,row=y) for x,y in path]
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
        if "ap" in actor:
            if actor["ap"] < 1:
                break
            cost = 1
            if MOVEMENT_RANDOM in battle:
                rule = cost_at(board,cell)
                chance = rule[CHANCE]
                if chance and draw(battle[MOVEMENT_RANDOM]) < chance:
                    cost += rule[EXTRA_COST]
            actor["ap"] -= cost
            charges.append(dict(position=cell, cost=cost, balanceAfter=actor["ap"]))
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
        starts = board[unit[SIDE] + SPAWN_SUFFIX]
        return [unit[POSITION], *starts]

    positions = find_placement(units, blocked, candidates, lambda unit, pos: footprint(unit, pos, board))
    require(positions is not None, rule_codes.PARTY_FORMATION_INVALID, "체급에 맞는 시작 칸이 부족합니다.")
    for unit, position in zip(units, positions):
        unit[POSITION] = position


def preview(battle, actor):
    board = battle[BATTLEFIELD]
    result = {}
    for _, pos, path in routes(battle, actor, limit=actor["ap"]):
        if not path or point(pos) in result:
            continue
        rules = [board[AP_COSTS][board["tiles"][y][x]] for x,y in path]
        result[point(pos)] = dict(position=pos,
            minimumApCost=sum(r[BASE_COST] + (r[EXTRA_COST] if r[CHANCE] == SCALE else 0)
                              for r in rules),
            maximumApCost=sum(r[BASE_COST] + (r[EXTRA_COST] if r[CHANCE] else 0)
                              for r in rules),
            expectedApCost=sum(r[BASE_COST]*SCALE + r[CHANCE]*r[EXTRA_COST]
                               for r in rules)/SCALE)
    return list(result.values())
