"""필드의 이동 가능 범위와 이동 비용, 몬스터 배회 규칙."""

import random
import secrets

from app import rule_codes
from app.postgres_game_points import recover
from slime_engine.costs import BASIS_POINTS, charge_step
from slime_engine.geometry import distance, point
from slime_engine.terrain import (
    permits_field_step,
    enumerate_bridge_cells as enumerate_bridge_cells,
    find_bridge_surface,
    resolve_bridge_step,
)
from app.rule_errors import require
from app.domain import game_states
from app.domain.field_terrain import TERRAIN, overlaps_safe_zone
from slime_engine.battlefield import TILES
from slime_engine.terrain_costs import FP, field_tile_at
from app.domain.vitality import SPAWN
from slime_engine.facing import DOWN, FACING_VECTORS, LEFT, RIGHT, UP, facing_toward

LAST_MOVEMENT_COST = "lastMovementCost"
COST_VERSION = "costVersion"
CODES = "codes"
COSTS = "costs"
CELLS = "cells"
EDGES = "edges"
ROAM_ORDER = (UP, RIGHT, DOWN, LEFT)
TURN = "turn"


def can_step(field: dict, start: dict, end: dict) -> bool:
    """플레이어 이동과 몬스터 배회에 같은 지형과 배치물 경계를 적용한다."""
    return permits_field_step(
        field[TERRAIN], start, end, walkable=field[CELLS], blocked_edges=field[EDGES],
    )


def charge(field, name, data, pos, now, request_id):
    if field.get("town"):
        point(pos)  # 무료 이동도 영수증을 기록하기 전에 좌표를 확인한다.
        data[LAST_MOVEMENT_COST] = dict(
            cost=0,
            mapId=name,
            requestId=request_id,
            at=now,
            position=pos,
            origin=data["position"],
            balanceAfter=data.get(FP),
        )
        return
    tile = field_tile_at(field[TERRAIN], field[TILES], field[CODES], pos)
    cost = field[COSTS][tile]
    require(cost, rule_codes.UNREACHABLE, "통행할 수 없는 지형입니다.")
    recover(data, now)
    before = data[FP]
    charge_result = charge_step(before, cost, lambda: secrets.randbelow(BASIS_POINTS))
    require(charge_result is not None, rule_codes.INSUFFICIENT_FP, "이동 FP가 부족합니다.")
    data[FP] = charge_result.balance_after
    data[LAST_MOVEMENT_COST] = dict(
        cost,
        roll=charge_result.roll,
        appliedExtraCost=charge_result.extra,
        cost=charge_result.cost,
        balanceBefore=before,
        balanceAfter=charge_result.balance_after,
        tileId=tile,
        mapId=name,
        version=field[COST_VERSION],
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
