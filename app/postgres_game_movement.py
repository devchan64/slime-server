"""전투 지형과 비용을 고정하고 경로 미리보기와 실제 AP 정산을 분리한다."""
from app import rule_codes
from functools import lru_cache
from hashlib import sha256
from heapq import heappop, heappush
from secrets import token_hex

import yaml

from app.content_release import collect
from app.postgres_game_world import point, distance
from app.rule_errors import require
from slime_core.battle_facing import movement_facings


# 필드와 전투에서 r, e 코드의 의미가 다르다.
CODES = dict(g="grass", d="dew", f="flowers", p="road", r="boulder", t="wall", w="water",
             a="ash", b="boulder", v="gravel", l="leaf-litter", m="moss", u="mud", c="paving",
             e="reed-bed", s="stone", y="wall", x="wall", h="shallow-water", q="deep-water",
             k="cactus", R="dry-soil-branches", A="wind-swept-grass", B="upland-grass-earth",
             C="upland-rock-grass", D="golden-grain-field", E="tilled-furrows", F="farm-embankment",
             G="fallen-orchard-fruit", H="dirt-road", I="stone-road", J="fractured-bedrock",
             K="angular-quarry-scree")
SCALE = 10000


@lru_cache(maxsize=1)
def costs():
    raw = yaml.safe_load(collect()["ledger/movement/terrain-costs.yaml"])["data"]
    rows = {row["tileId"]: row["ap"] for row in raw["rows"]}
    if raw["rollTarget"] != "destination_tile" or not set(CODES.values()) <= rows.keys():
        raise ValueError("전투 지형 이동 비용을 확인하세요.")
    for row in rows.values():
        if row is not None and (row["baseCost"] != 1 or not 0 <= row["extraChanceBasisPoints"] <= SCALE
                                or row["extraCost"] < 0):
            raise ValueError("지원하지 않는 전투 이동 비용입니다.")
    return raw["version"], rows


def surface(raw):
    version, rows = costs()
    tiles = [[CODES[code] for code in line] for line in raw["terrain"]]
    heights = [[int(v) for v in line] for line in raw["elevations"]]
    bridges = []
    for bridge in raw.get("bridges", []):
        x, y = point(bridge["start"])
        a, b = point(bridge["end"])
        if (x == a) == (y == b):
            raise ValueError("교량의 시작점과 끝점을 확인하세요.")
        dx, dy = (a > x)-(a < x), (b > y)-(b < y)
        cells = [dict(column=x+i*dx, row=y+i*dy) for i in range(abs(x-a)+abs(y-b)+1)]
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
    if "apCosts" in battle["battlefield"]:
        battle["movementRandom"] = dict(seed=token_hex(32), counter=0)
        battle["apRecoveryPolicyVersion"] = 2


def can_step(board, start, end):
    x,y = point(start)
    a,b = point(end)
    if abs(x-a)+abs(y-b) != 1 or not (0 <= a < board["columns"] and 0 <= b < board["rows"]):
        return False
    for cells in board.get("bridges", []):
        if (start in cells[1:-1] or end in cells[1:-1]) and (start not in cells or end not in cells):
            return False
    diff = abs(board["elevations"][y][x] - board["elevations"][b][a])
    if board.get("terrainMovementVersion", 2) == 2:
        return diff <= 1
    return not diff or any((e["start"],e["end"]) in ((start,end),(end,start)) for e in board.get("ramps", []))


SIZE_RANK = {"small": 0, "medium": 1, "large": 2, "huge": 3}


def size_rank(unit):
    fallback = "large" if unit.get("appearance") == "giant" else "medium"
    return SIZE_RANK[unit.get("sizeClass") or fallback]


def footprint(unit, position, board):
    width = 2 if size_rank(unit) >= 2 else 1
    x = min(position["column"], board["columns"] - width)
    y = min(position["row"], board["rows"] - width)
    return {(x + dx, y + dy) for dx in range(width) for dy in range(width)}


def occupied(battle, actor):
    board = battle["battlefield"]
    cells = {point(p) for p in board["blocked"]}
    for unit in battle["units"]:
        if unit["id"] != actor["id"] and unit["hp"]:
            cells.update(footprint(unit, unit["position"], board))
    return cells


def cost_at(board, pos):
    x, y = point(pos)
    return board["apCosts"][board["tiles"][y][x]]


def routes(battle, actor, *, limit=None, conservative=False):
    """누적 비용, 걸음 수, 행·열 순서로 경로를 생성한다."""
    board = battle["battlefield"]
    blocked = occupied(battle, actor)
    x, y = point(actor["position"])
    queue = [(0, 0, y, x, ())]
    seen = {}
    while queue:
        total, steps, y, x, path = heappop(queue)
        if seen.get((x,y), steps+1) <= steps:
            continue
        seen[x,y] = steps
        pos = dict(column=x, row=y)
        yield total, pos, path
        if limit is not None and steps >= limit:
            continue
        for a,b in ((x,y-1),(x-1,y),(x+1,y),(x,y+1)):
            dest = dict(column=a,row=b)
            if not can_step(board,pos,dest) or footprint(actor,dest,board) & blocked:
                continue
            weight = SCALE
            if "apCosts" in board:
                cost = cost_at(board,dest)
                chance = cost["extraChanceBasisPoints"]
                weight = SCALE*cost["baseCost"] + (SCALE if conservative and chance else chance)*cost["extraCost"]
            heappush(queue,(total+weight,steps+1,b,a,path+((a,b),)))


def approach(battle, actor, targets, ranges):
    best = None
    for total, pos, path in routes(battle,actor,conservative=actor["side"]=="ally"):
        if best and total > best[0]:
            break
        for target in targets:
            steps = distance(point(pos),point(target["position"]))
            if any(lo <= steps <= hi for lo,hi in ranges):
                if best is None or target["id"] < best[1]:
                    first = dict(column=path[0][0],row=path[0][1]) if path else None
                    best = total,target["id"],first,target
    return best


def path_to(battle, actor, dest):
    limit = actor.get("ap",1) if "movementRandom" in battle else 1
    for _, pos, path in routes(battle,actor,limit=limit):
        if pos == dest and path:
            return [dict(column=x,row=y) for x,y in path]
    return []


def draw(state):
    limit = (1 << 256) - (1 << 256) % SCALE
    while True:
        value = int.from_bytes(sha256(f"{state['seed']}:{state['counter']}".encode()).digest(), "big")
        state["counter"] += 1
        if value < limit:
            return value % SCALE


def move(battle, actor, dest):
    path = path_to(battle, actor, dest)
    require(path, rule_codes.UNREACHABLE, "이동할 수 없는 칸입니다.")
    board = battle["battlefield"]
    origin = dict(actor["position"])
    traversed = []
    charges = []
    for cell in path:
        if "ap" in actor:
            if actor["ap"] < 1:
                break
            cost = 1
            if "movementRandom" in battle:
                rule = cost_at(board,cell)
                chance = rule["extraChanceBasisPoints"]
                if chance and draw(battle["movementRandom"]) < chance:
                    cost += rule["extraCost"]
            actor["ap"] -= cost
            charges.append(dict(position=cell, cost=cost, balanceAfter=actor["ap"]))
        traversed.append(cell.copy())
        actor["position"] = cell
        if actor.get("protectingId") or actor.get("protectedById"):
            from app.guard_links import release_broken_links
            release_broken_links(battle)
    if "movementRandom" in battle and actor is battle["units"][battle.get("actorIndex",0)]:
        battle["lastMovement"] = dict(turnId=battle["turnId"], unitId=actor["id"], requestedPosition=dest,
                                      movementStopped=actor["position"] != dest, movementCharges=charges)

    # AP 소진으로 중단되면 미리보기의 남은 칸을 연출에 포함하지 않는다.
    if not traversed:
        return None
    facings = movement_facings(origin, traversed)
    actor["facing"] = facings[-1]
    return dict(origin=origin, path=traversed, pathFacings=facings,
                position=traversed[-1], facing=facings[-1], movementStopped=actor["position"] != dest)


def fit_spawns(battle):
    board = battle["battlefield"]
    if "movementRandom" not in battle:
        return
    units = sorted(battle["units"], key=size_rank, reverse=True)
    blocked = {point(cell) for cell in board["blocked"]}

    @lru_cache(maxsize=None)
    def place(index, taken):
        if index == len(units):
            return True
        unit = units[index]
        starts = board[unit["side"] + "Spawns"]
        for pos in [unit["position"], *starts]:
            cells = footprint(unit, pos, board)
            if not cells & taken and place(index+1, taken | cells):
                unit["position"] = pos
                return True
        return False

    require(place(0, frozenset(blocked)), rule_codes.PARTY_FORMATION_INVALID, "체급에 맞는 시작 칸이 부족합니다.")


def preview(battle, actor):
    board = battle["battlefield"]
    result = {}
    for _, pos, path in routes(battle, actor, limit=actor["ap"]):
        if not path or point(pos) in result:
            continue
        rules = [board["apCosts"][board["tiles"][y][x]] for x,y in path]
        result[point(pos)] = dict(position=pos,
            minimumApCost=sum(r["baseCost"] + (r["extraCost"] if r["extraChanceBasisPoints"] == SCALE else 0)
                              for r in rules),
            maximumApCost=sum(r["baseCost"] + (r["extraCost"] if r["extraChanceBasisPoints"] else 0)
                              for r in rules),
            expectedApCost=sum(r["baseCost"]*SCALE + r["extraChanceBasisPoints"]*r["extraCost"]
                               for r in rules)/SCALE)
    return list(result.values())
