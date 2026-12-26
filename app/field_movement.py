"""필드의 이동 가능 범위와 이동 비용, 몬스터 배회 규칙."""

import random
import secrets

from app import rule_codes
from app.postgres_game_points import recover
from slime_engine.costs import BASE_COST, BASIS_POINTS, roll_extra_cost
from slime_engine.geometry import distance, point
from slime_engine.terrain import (
    contains,
    permits_elevation_change,
    enumerate_bridge_cells as enumerate_bridge_cells,
    find_bridge_surface,
    resolve_bridge_step,
    surface_height,
)
from app.rule_errors import require
from app.domain import game_states
from app.domain.field_terrain import HEIGHT_MOVEMENT, MOVEMENT_VERSION, RAMP_MOVEMENT, TERRAIN, overlaps_safe_zone
from app.domain.vitality import SPAWN
from slime_engine.facing import DOWN, FACING_VECTORS, LEFT, RIGHT, UP, facing_toward

CELLS = "cells"
EDGES = "edges"
ROAD = "road"
ROAM_ORDER = (UP, RIGHT, DOWN, LEFT)
TURN = "turn"


def can_step(field: dict, start: dict, end: dict) -> bool:
    a, b = point(start), point(end)
    terrain = field[TERRAIN]
    if distance(a, b) != 1 or b not in field[CELLS] or frozenset((a, b)) in field[EDGES]:
        return False
    if not contains(terrain, start):
        return False
    if not resolve_bridge_step(start, end, terrain):
        return False

    # 이전 필드에는 경사로 규칙을 적용하고 알 수 없는 버전은 거부한다.
    version = terrain.get(MOVEMENT_VERSION, RAMP_MOVEMENT)
    # 미등록 버전에서도 손상된 고도표의 읽기 오류는 숨기지 않는다.
    allowed = permits_elevation_change(
        terrain, start, end, height_at=surface_height,
        use_ramps=version == RAMP_MOVEMENT, coordinates_only=True,
    )
    return version in (HEIGHT_MOVEMENT, RAMP_MOVEMENT) and allowed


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
    tile = ROAD if find_bridge_surface(pos, field[TERRAIN]) else field["codes"][field["tiles"][y][x]]
    cost = field["costs"][tile]
    require(cost, rule_codes.UNREACHABLE, "통행할 수 없는 지형입니다.")
    recover(data, now)
    before = data["fp"]
    require(before >= cost[BASE_COST], rule_codes.INSUFFICIENT_FP, "이동 FP가 부족합니다.")
    roll, extra = roll_extra_cost(cost, lambda: secrets.randbelow(BASIS_POINTS))
    data["fp"] -= cost[BASE_COST] + extra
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
            for offset in range(len(ROAM_ORDER)):
                direction = ROAM_ORDER[(movement[TURN] + offset) % len(ROAM_ORDER)]
                dx, dy = FACING_VECTORS[direction]
                pos = dict(column=x + dx, row=y + dy)
                if (
                    point(pos) not in field.get("spawn_cells", field[CELLS])
                    or point(pos) in occupied
                    or not can_step(field, monster["position"], pos)
                ):
                    continue
                if distance(point(pos), point(movement["origin"])) > movement["radius"]:
                    continue
                if overlaps_safe_zone(pos, size, field[TERRAIN], field[SPAWN]):
                    continue
                occupied.discard((x, y))
                occupied.add(point(pos))
                monster.update(facing=facing_toward(monster["position"], pos), position=pos)
                break
            movement[TURN] += 1
        movement["nextAt"] = now + random.uniform(0.6, 1.4) * movement["interval"]
        changed = True
    return changed
