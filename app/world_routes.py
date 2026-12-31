"""공개 출구와 정적 지형만 이용한다. 길 안내는 이동이나 좌석 예약, FP 추첨을 하지 않는다."""
from collections import deque
from heapq import heappop, heappush
from typing import NamedTuple

from slime_engine.costs import BASE_COST, BASIS_POINTS, CHANCE, EXTRA_COST
from slime_engine.geometry import point
from slime_engine.layout import CONNECTIONS, TARGET
from slime_engine.terrain_costs import field_tile_at

from app.domain.field_terrain import CELLS, ROAD_BUFFER, TERRAIN
from app.field_movement import CODES, COSTS, COST_VERSION, TILES, can_step
from app.waypoints import ID, waypoint_arrival

TOWN = "town"
VIEW = "view"
DIRECTIONS = ((-1, 0), (0, -1), (0, 1), (1, 0))


def position(cell):
    return dict(column=cell[0], row=cell[1])


def protected(field, cell):
    return field.get(TOWN) or cell in field.get(ROAD_BUFFER, ())


def step_cost(field, cell):
    if field.get(TOWN):
        return 0, 0
    tile = field_tile_at(field[TERRAIN], field[TILES], field[CODES], position(cell))
    rule = field[COSTS][tile]
    extra = rule[EXTRA_COST] if rule[CHANCE] else 0
    return rule[BASE_COST] * BASIS_POINTS + rule[CHANCE] * extra, rule[BASE_COST] + extra


class Walk(NamedTuple):
    expected: int
    steps: int
    cells: tuple
    maximum: int


def paths_to_exits(field, origin, exits, safe_only):
    """기대 비용·걸음 수·열과 행 순으로 각 출구까지의 경로를 확정한다."""
    if safe_only and not protected(field, origin):
        return {}
    pending = [Walk(0, 0, (origin,), 0)]
    remaining = set(exits)
    visited = set()
    results = {}
    while pending and remaining:
        path = heappop(pending)
        here = path.cells[-1]
        if here in visited:
            continue
        visited.add(here)
        if here in remaining:
            results[here] = path
            remaining.remove(here)
        for dx, dy in DIRECTIONS:
            cell = here[0] + dx, here[1] + dy
            if cell in visited or cell not in field[CELLS] or (safe_only and not protected(field, cell)):
                continue
            if not can_step(field, position(here), position(cell)):
                continue
            cost, maximum = step_cost(field, cell)
            heappush(pending, Walk(path.expected + cost, path.steps + 1, path.cells + (cell,), path.maximum + maximum))
    return results


class Leg(NamedTuple):
    origin: str
    start: tuple
    gate: dict
    walk: Walk


def shortest_routes(fields, visible, origin, start, destination, safe_only):
    """같은 전환 수의 첫 출구 대안을 보존한다. 같은 출구로 들어오는 더 긴 우회는 생략한다."""
    pending = deque([(origin, start, [])])
    seen = set()
    routes = {}
    while pending:
        name, cell, legs = pending.popleft()
        if routes and len(legs) >= len(next(iter(routes.values()))):
            break
        field = fields[name]
        gates = [gate for gate in field[CONNECTIONS] if gate[TARGET] in visible]
        paths = paths_to_exits(field, cell, map(point, gates), safe_only)
        for gate in gates:
            target = gate[TARGET]
            if point(gate) not in paths or target == origin:
                continue
            first = legs[0].gate[ID] if legs else gate[ID]
            if first in routes:
                continue
            arrival = point(waypoint_arrival(field[VIEW], gate, fields[target][VIEW]))
            key = first, target, arrival
            if key in seen or (safe_only and not protected(fields[target], arrival)):
                continue
            seen.add(key)
            path = legs + [Leg(name, cell, gate, paths[point(gate)])]
            if target == destination:
                routes[first] = path
            else:
                pending.append((target, arrival, path))
    return list(routes.values())


def describe(fields, legs):
    unsafe = []
    expected = maximum = steps = 0
    for leg in legs:
        field = fields[leg.origin]
        if any(not protected(field, cell) for cell in leg.walk.cells):
            unsafe.append(leg.origin)
        expected += leg.walk.expected
        maximum += leg.walk.maximum
        steps += leg.walk.steps
    last = legs[-1]
    target = last.gate[TARGET]
    arrival = point(waypoint_arrival(fields[last.origin][VIEW], last.gate, fields[target][VIEW]))
    if not protected(fields[target], arrival):
        unsafe.append(target)
    return dict(maps=[leg.gate[TARGET] for leg in legs], firstExit=legs[0].gate[ID],
                firstWalk=[position(cell) for cell in legs[0].walk.cells[1:]],
                steps=steps, expectedFp=expected / BASIS_POINTS, maximumFp=maximum, exposedMaps=unsafe)


def compare(fields, visible, origin, start, destination):
    safe = shortest_routes(fields, visible, origin, start, destination, True)
    options = safe or shortest_routes(fields, visible, origin, start, destination, False)
    result = []
    for legs in options:
        versions = {fields[leg.origin].get(COST_VERSION) for leg in legs if not fields[leg.origin].get(TOWN)}
        partial = len(versions) > 1 or None in versions
        priced = legs[:1] if partial else legs
        economical = []
        for leg in priced:
            exit_cell = point(leg.gate)
            paths = paths_to_exits(fields[leg.origin], leg.start, [exit_cell], False)
            economical.append(leg._replace(walk=paths[exit_cell]))
        result.append(dict(protected=describe(fields, priced) if safe else None,
                           economy=describe(fields, economical), partial=partial,
                           maps=[leg.gate[TARGET] for leg in legs]))
    return result


def _has_road_data(field):
    return isinstance(field, dict) and (
        field.get(TOWN) is True or isinstance(field.get(ROAD_BUFFER), (set, frozenset))
    )


def _public_gate(gate, field, fields):
    """표시 전용 값이다. 불완전한 연결은 원래 응답으로 남기며 실제 전환 검사는 그대로 둔다."""
    if not isinstance(gate, dict) or not isinstance(gate.get(TARGET), str):
        return gate
    target = fields.get(gate[TARGET])
    if not _has_road_data(target):
        return gate
    try:
        arrival = waypoint_arrival(field[VIEW], gate, target[VIEW])
    except (KeyError, TypeError, ValueError):
        return gate
    if not all(type(value) is int for value in (*point(gate), *point(arrival))):
        return gate
    return dict(gate, roadProtection=dict(
        here=bool(protected(field, point(gate))),
        arrival=bool(protected(target, point(arrival))),
    ))


def with_gate_protection(view, field, fields):
    """공개 필터를 통과한 출구에만 안내를 추가한다. 공유 지도나 이전 응답은 고치지 않는다."""
    if not view.get(CONNECTIONS) or not _has_road_data(field):
        return view
    return dict(view, connections=[_public_gate(gate, field, fields) for gate in view[CONNECTIONS]])
