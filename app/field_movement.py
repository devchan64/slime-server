"""필드의 이동 가능 범위와 이동 비용, 몬스터 배회 규칙."""

import random
import secrets
from functools import partial
from operator import itemgetter

from app import rule_codes
from app.domain import world_gear
from app.postgres_game_points import recover
from slime_engine.costs import BASIS_POINTS, charge_step
from slime_engine.geometry import point
from slime_engine.field_spawn import ROAM_ORDER as ROAM_ORDER, TURN, roam_destination
from slime_engine.terrain import (
    permits_field_step,
    enumerate_bridge_cells as enumerate_bridge_cells,
    find_bridge_surface,
    resolve_bridge_step,
)
from app.rule_errors import require
from app.domain import game_states
from app.domain.field_encounter import MONSTERS, STATE
from app.domain.field_terrain import CELLS, EDGES, TERRAIN, monster_spawn_cells
from app.domain.battle_footprint import ID, POSITION
from slime_engine.battlefield import TILES
from slime_engine.terrain_costs import FP, field_tile_at
from app.domain.vitality import SPAWN
from slime_engine.facing import facing_toward

LAST_MOVEMENT_COST = "lastMovementCost"
COST_VERSION = "costVersion"
CODES = "codes"
COSTS = "costs"
MOVEMENT = "movement"
SIZES = "sizes"
MOVEMENT_MODE = "mode"
ROAM = "ROAM"
NEXT_AT = "nextAt"
INTERVAL = "interval"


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
    if world_gear.equipped(data, world_gear.REED_BOOTS):
        cost = world_gear.step_cost(tile, cost)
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


def roam(world: dict, field: dict, now: float) -> bool:
    """ID 순으로 점유를 갱신한다. 첫 예약은 이동하지 않고, 막힌 회차도 다음 방향과 시각으로 넘긴다."""
    changed = False
    occupied = {point(monster[POSITION]) for monster in world[MONSTERS]}
    for monster in sorted(world[MONSTERS], key=itemgetter(ID)):
        movement = monster.get(MOVEMENT, {})
        size = field[SIZES].get(monster[ID])
        if (
            not size
            or monster[STATE] != game_states.MONSTER_AVAILABLE
            or movement.get(MOVEMENT_MODE) != ROAM
            or movement[NEXT_AT] > now
            or movement[INTERVAL] <= 0
        ):
            continue
        if movement[NEXT_AT]:
            start = monster[POSITION]
            destination = roam_destination(
                start, movement, size, field[TERRAIN], field[SPAWN],
                allowed=monster_spawn_cells(field, size), occupied=occupied, can_step=partial(can_step, field),
            )
            if destination is not None:
                occupied.discard(point(start))
                occupied.add(point(destination))
                monster.update(facing=facing_toward(start, destination), position=destination)
            movement[TURN] += 1
        movement[NEXT_AT] = now + random.uniform(0.6, 1.4) * movement[INTERVAL]
        changed = True
    return changed
