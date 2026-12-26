"""필드의 이동 가능 범위와 이동 비용, 몬스터 배회 규칙."""

import random
import secrets

from app import rule_codes
from app.postgres_game_points import recover
from app.postgres_game_world import distance, point
from app.rule_errors import require
from slime_core import game_states
from slime_core.battle_facing import facing_toward

ROAD = "road"


def enumerate_bridge_cells(current_bridge_record):
    current_start_cell = current_bridge_record["start"]
    current_end_cell = current_bridge_record["end"]
    current_column_delta = current_end_cell["column"] - current_start_cell["column"]
    current_row_delta = current_end_cell["row"] - current_start_cell["row"]
    current_span_length = abs(current_column_delta) + abs(current_row_delta)
    current_column_step = (current_column_delta > 0) - (current_column_delta < 0)
    current_row_step = (current_row_delta > 0) - (current_row_delta < 0)
    return [
        dict(
            column=current_start_cell["column"] + current_column_step * current_step_index,
            row=current_start_cell["row"] + current_row_step * current_step_index,
        )
        for current_step_index in range(current_span_length + 1)
    ]


def find_bridge_surface(current_cell_position, current_map_definition):
    return next(
        (
            current_bridge_record
            for current_bridge_record in current_map_definition.get("bridges", [])
            if current_cell_position in enumerate_bridge_cells(current_bridge_record)[1:-1]
        ),
        None,
    )


def resolve_bridge_step(current_start_cell, current_end_cell, current_map_definition):
    for current_cell_position in (current_start_cell, current_end_cell):
        current_bridge_record = find_bridge_surface(current_cell_position, current_map_definition)
        if current_bridge_record:
            current_bridge_cells = enumerate_bridge_cells(current_bridge_record)
            if current_start_cell not in current_bridge_cells or current_end_cell not in current_bridge_cells:
                return False
    return True


def can_step(field, start, end):
    a, b = point(start), point(end)
    terrain = field["terrain"]
    if distance(a, b) != 1 or b not in field["cells"] or frozenset((a, b)) in field["edges"]:
        return False
    if not (0 <= a[0] < terrain["columns"] and 0 <= a[1] < terrain["rows"]):
        return False
    if not resolve_bridge_step(start, end, terrain):
        return False

    def elevation(pos):
        bridge = find_bridge_surface(pos, terrain)
        if bridge:
            return bridge["elevation"]
        return terrain["elevations"][pos["row"]][pos["column"]] if "elevations" in terrain else 0

    delta = abs(elevation(start) - elevation(end))
    version = terrain.get("terrainMovementVersion", 1)
    if version == 2:
        return delta <= 1
    return version == 1 and (
        not delta or any({point(r["start"]), point(r["end"])} == {a, b} for r in terrain.get("ramps", []))
    )


def charge(field, name, data, pos, now, request_id):
    x, y = point(pos)
    if field.get("town"):
        data["lastMovementCost"] = dict(
            cost=0,
            mapId=name,
            requestId=request_id,
            at=now,
            position=pos,
            origin=data["position"],
            balanceAfter=data.get("fp"),
        )
        return
    tile = ROAD if find_bridge_surface(pos, field["terrain"]) else field["codes"][field["tiles"][y][x]]
    cost = field["costs"][tile]
    require(cost, rule_codes.UNREACHABLE, "통행할 수 없는 지형입니다.")
    recover(data, now)
    before = data["fp"]
    require(before >= cost["baseCost"], rule_codes.INSUFFICIENT_FP, "이동 FP가 부족합니다.")
    chance = cost["extraChanceBasisPoints"]
    roll = secrets.randbelow(10000) if chance else None
    extra = cost["extraCost"] if chance and roll < chance else 0
    data["fp"] -= cost["baseCost"] + extra
    data["lastMovementCost"] = dict(
        cost,
        roll=roll,
        appliedExtraCost=extra,
        cost=before - data["fp"],
        balanceBefore=before,
        balanceAfter=data["fp"],
        tileId=tile,
        mapId=name,
        version=field["costVersion"],
        position=pos,
        requestId=request_id,
        origin=data["position"],
        at=now,
    )


def roam(world, field, now):
    changed = False
    occupied = {point(m["position"]) for m in world["monsters"]}
    for monster in sorted(world["monsters"], key=lambda m: m["id"]):
        movement = monster.get("movement", {})
        size = field["sizes"].get(monster["id"])
        if (
            not size
            or monster["state"] != game_states.MONSTER_AVAILABLE
            or movement.get("mode") != "ROAM"
            or movement["nextAt"] > now
            or movement["interval"] <= 0
        ):
            continue
        if movement["nextAt"]:
            x, y = point(monster["position"])
            for offset in range(4):
                dx, dy = ((0, -1), (1, 0), (0, 1), (-1, 0))[(movement["turn"] + offset) % 4]
                pos = dict(column=x + dx, row=y + dy)
                if (
                    point(pos) not in field.get("spawn_cells", field["cells"])
                    or point(pos) in occupied
                    or not can_step(field, monster["position"], pos)
                ):
                    continue
                if distance(point(pos), point(movement["origin"])) > movement["radius"]:
                    continue
                span = 2 if size in ("large", "huge") else 1
                left = min(x + dx, field["terrain"]["columns"] - span)
                top = min(y + dy, field["terrain"]["rows"] - span)
                spawn = field["spawn"]
                if any(
                    distance((left + i, top + j), point(spawn["startPoint"])) <= spawn["safeRadius"]
                    for i in range(span)
                    for j in range(span)
                ):
                    continue
                occupied.discard((x, y))
                occupied.add(point(pos))
                monster.update(facing=facing_toward(monster["position"], pos), position=pos)
                break
            movement["turn"] += 1
        movement["nextAt"] = now + random.uniform(0.6, 1.4) * movement["interval"]
        changed = True
    return changed
