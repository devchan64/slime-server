"""전투 지형과 비용을 고정하고 경로 미리보기와 실제 AP 정산을 분리한다."""
from app import rule_codes
from app.domain import swordplay as sword
from functools import lru_cache
from operator import itemgetter
from app.domain.battle_footprint import BATTLEFIELD as BATTLEFIELD
from app.domain.battle_footprint import ID, POSITION, UNITS, SIZE_RANK as SIZE_RANK, footprint, size_rank as size_rank
from app.domain.action_points import AP, battle_recovery_settings, future_ap_limit
from app.domain.battle_stats import HP
from slime_engine.battle_routes import MOVED_STEPS, MOVEMENT_POLICY, PROGRESSIVE
from slime_engine.battle_routes import AP_COSTS, battle_routes, battle_step_charge, forecast_route, occupied_cells, reachable_steps
from slime_engine.costs import BASIS_POINTS as SCALE
from slime_engine.routes import best_approach, first_arrivals, path_cells
from slime_engine.simulation import movement_roll
from secrets import token_hex

from app.terrain_costs import release_costs
from slime_engine.terrain_costs import TerrainCosts, battle_cost_surface

from app.content_release import collect
from slime_engine.battlefield import (
    MOVEMENT_TILES as CODES, TILES, permits_battle_step as can_step,
)
from slime_engine.targeting import PROTECTED_BY_ID, PROTECTING_ID
from slime_engine.spawn import SIDE as SIDE, plan_formation
from slime_engine.geometry import BLOCKED
from app.rule_errors import require
from slime_engine.facing import movement_facings


SEED = "seed"
COUNTER = "counter"
MOVEMENT_RANDOM = "movementRandom"
MAX_REACHABLE_STEPS = "maxReachableSteps"
ALLY = "ally"


@lru_cache(maxsize=1)
def costs():
    table = release_costs(collect())
    return table.version, table.ap


def surface(raw: dict, *, table: TerrainCosts | None = None) -> dict:
    """전투가 시작할 때 사용할 AP 규칙을 캐시와 분리해 저장한다."""
    # 이전 호출은 설치된 비용표를 사용한다. 월드에서 시작하는 전투는 해당 월드의 배포본을 유지한다.
    version, rows = costs() if table is None else (table.version, table.ap)
    return battle_cost_surface(raw, version, rows, codes=CODES)


def initialize_movement(battle, *, catalog=None):
    """지형 비용이 있는 전투만 회복 정책을 저장한다. 검증 실패 시 난수 상태도 만들지 않는다."""
    if AP_COSTS in battle[BATTLEFIELD]:
        recovery = battle_recovery_settings(catalog if catalog is not None else {})
        battle[BATTLEFIELD] = {**battle[BATTLEFIELD], MOVEMENT_POLICY: PROGRESSIVE}
        battle[MOVEMENT_RANDOM] = dict(seed=token_hex(32), counter=0)
        battle.update(recovery)


def occupied(battle, actor):
    board = battle[BATTLEFIELD]
    # 전투 이동은 행동자와 쓰러진 유닛을 제외한다. 동행자 복원은 전원을 유지한다.
    others = (unit for unit in battle[UNITS] if unit[ID] != actor[ID] and unit[HP])
    return occupied_cells(board, board[BLOCKED], others)


def routes(battle, actor, *, limit=None, conservative=False):
    """한 번의 이동은 기본 비용 합으로, 장기 접근은 현재 잔액과 이후 턴의 한도로 검사한다."""
    if actor.get(sword.STOPPED):
        # 요격을 당해도 현재 칸에서 가능한 공격은 선택할 수 있다.
        yield 0, actor[POSITION], ()
        return
    uses_ap = MOVEMENT_RANDOM in battle
    long_route = uses_ap and limit is None and AP in actor
    yield from battle_routes(
        battle[BATTLEFIELD], actor, occupied(battle, actor), conservative=conservative,
        limit=None if uses_ap else limit,
        base_ap_budget=limit if uses_ap else None,
        first_step_ap=actor[AP] if long_route else None,
        future_step_ap=future_ap_limit(actor, battle) if long_route else None,
    )


def approach(battle, actor, targets, ranges):
    """아군은 최대 비용으로 경로를 평가하고 같은 비용에서는 대상 ID가 작은 쪽을 택한다."""
    candidates = routes(battle, actor, conservative=actor[SIDE] == ALLY)
    return best_approach(candidates, targets, ranges, position=itemgetter(POSITION), priority=itemgetter(ID))


def attack_approach(battle: dict, actor: dict, targets: list[dict], options):
    """각 (사거리, 비용)에서 이동 후 잔액이나 이후 회복으로 감당할 수 있는 공격만 고려한다."""
    future = future_ap_limit(actor, battle)
    if AP not in actor or future is None or all(cost <= future for _, cost in options):
        return approach(battle, actor, targets, [interval for interval, _ in options])

    def affordable_ranges(path):
        # 가능한 최저 비용만 뺀다. 확률 비용이 실제로 발생하면 다음 행동에서 다시 판단한다.
        minimum = forecast_route(battle[BATTLEFIELD], path, moved=actor.get(MOVED_STEPS, 0)).minimum if MOVEMENT_RANDOM in battle else len(path)
        available = max(actor[AP] - minimum, future)
        return [interval for interval, cost in options if cost <= available]

    return approach(battle, actor, targets, affordable_ranges)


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


def validated_path(battle: dict, actor: dict, dest: dict | None) -> list[dict]:
    """명령 시점의 점유·지형·예산으로 검사한다. 거절 시 AP와 난수 순번을 유지한다."""
    path = path_to(battle, actor, dest)
    require(path, rule_codes.UNREACHABLE, "이동할 수 없는 칸입니다.")
    return path


def move(battle, actor, dest, *, after_step=None):
    return follow_path(battle, actor, validated_path(battle, actor, dest), after_step=after_step)


def follow_path(battle: dict, actor: dict, path: list[dict], *, after_step=None) -> dict | None:
    """같은 배치에서 검증한 경로를 한 번만 실행한다. 중간에 AP가 부족하면 도착한 칸까지만 반영한다."""
    dest = path[-1]
    board = battle[BATTLEFIELD]
    origin = dict(actor[POSITION])
    traversed = []
    charges = []
    draw_cost = (lambda: draw(battle[MOVEMENT_RANDOM])) if MOVEMENT_RANDOM in battle else None
    for cell in path:
        if AP in actor:
            charge = battle_step_charge(board, cell, actor[AP], draw=draw_cost, moved=actor.get(MOVED_STEPS, 0))
            if charge is None:
                break
            actor[AP] = charge.balance_after
            if board.get(MOVEMENT_POLICY) == PROGRESSIVE:
                actor[MOVED_STEPS] = actor.get(MOVED_STEPS, 0) + 1
            charges.append(dict(position=cell, cost=charge.cost, balanceAfter=charge.balance_after))
        traversed.append(cell.copy())
        actor[POSITION] = cell
        if after_step and after_step(battle, actor):
            break
        if actor.get(PROTECTING_ID) or actor.get(PROTECTED_BY_ID):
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
    formation = plan_formation(board, battle[UNITS])
    require(formation is not None, rule_codes.PARTY_FORMATION_INVALID, "체급에 맞는 시작 칸이 부족합니다.")
    for unit, position in formation:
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
        forecast = forecast_route(board, path, moved=actor.get(MOVED_STEPS, 0))
        option = dict(
            position=pos,
            minimumApCost=forecast.minimum,
            maximumApCost=forecast.maximum,
            expectedApCost=forecast.weighted / SCALE,
        )
        # 마지막 칸에서만 초과 지출하면 도착한다. 도착 자체가 불가능한 경로만 구분한다.
        if forecast.minimum > actor[AP]:
            furthest = reachable_steps(board, path, actor[AP], moved=actor.get(MOVED_STEPS, 0))
            if furthest < len(path):
                option[MAX_REACHABLE_STEPS] = furthest
        result.append(option)
    return result
