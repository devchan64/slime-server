"""오픈월드 채널 잠금 안에서 개체별 흔적을 갱신한다. 내부 기록은 필드에 그대로 공개하지 않는다."""
from math import ceil

from slime_engine.facing import facing_toward
from slime_engine.field_spawn import in_safe_zone
from slime_engine.geometry import grid_distance, point

from app.domain import game_states, monster_species, spore_snail, world_channels, world_season
from app.domain.battle_footprint import ID, POSITION
from app.domain.field_encounter import INSTANCE_ID, MONSTERS, STATE
from app.domain.field_terrain import CELLS
from app.domain.vitality import SPAWN
from app.field_monster_view import ENCOUNTER, FIELD_SLOTS, SPECIES_ID
from app.field_movement import INTERVAL, MOVEMENT, MOVEMENT_MODE, ROAM, can_step, roam

FOOTPRINT = "footprint"
TRACE_KINDS = {spore_snail.SPECIES: "slime", monster_species.FIELD_RABBIT: "grass"}
HISTORY = "worldTracks"
TRACES = "traces"
REPLACED = "replacedTraces"
SEQUENCE = "sequence"
REFRESH = "refreshAt"
EXPIRES = "expiresAt"
CREATED = "createdAt"
LIFETIME = 180
ALIVE = frozenset((game_states.MONSTER_AVAILABLE, game_states.MONSTER_RESERVED, game_states.MONSTER_ENGAGED))


def retention(interval):
    return min(24, max(3, ceil(120 / interval)))


def eligible(field, cell):
    return point(cell) in field[CELLS] and not in_safe_zone(cell, field[SPAWN])


def habitat_cell(field, origin):
    """두 번째 거리도 실제로 이동 가능한 경로만 사용한다. 같은 거리에서는 행과 열 순으로 고른다."""
    visited = {point(origin)}
    frontier = [origin]
    for _ in range(2):
        candidates = {}
        for start in frontier:
            x, y = point(start)
            for key in ((x, y-1), (x-1, y), (x+1, y), (x, y+1)):
                if key in visited or key not in field[CELLS]:
                    continue
                cell = dict(column=key[0], row=key[1])
                if can_step(field, start, cell):
                    candidates[key] = cell
        visited.update(candidates)
        frontier = [candidates[key] for key in sorted(candidates, key=lambda pair: pair[::-1])]
        for cell in frontier:
            if eligible(field, cell):
                return cell
    return None


def species(field, monster):
    return field[FIELD_SLOTS].get(monster[ID], {}).get(ENCOUNTER, {}).get(SPECIES_ID)


def group_minimum(world, field, cell, kind):
    count = sum(other[STATE] in ALIVE and grid_distance(cell, other[POSITION]) <= 3
                and species(field, other) == kind for other in world[MONSTERS])
    return 4 if count >= 4 else 2 if count >= 2 else 1


def active_traces(monster, now):
    """전투 종료로 소멸하거나 재생성된 개체는 다음 틱 이전에도 이전 흔적을 읽을 수 없다."""
    history = monster.get(HISTORY)
    if not history or monster[STATE] not in ALIVE or history[INSTANCE_ID] != monster.get(INSTANCE_ID):
        return []
    return [trace for trace in history[TRACES] if trace[CREATED] <= now < trace[EXPIRES]]


def refresh(world, field, monster, origin, now):
    end = world[world_season.END]
    previous = monster.get(HISTORY)
    kind = species(field, monster)
    if now >= end or monster[STATE] not in ALIVE or not kind or not monster.get(INSTANCE_ID):
        return monster.pop(HISTORY, None) is not None
    instance = monster[INSTANCE_ID]
    if not previous or previous[INSTANCE_ID] != instance:
        previous = None
    history = dict(previous or {INSTANCE_ID: instance, SEQUENCE: 0}, traces=active_traces(monster, now))
    # 한도에서 밀려난 흔적은 원래 만료 시각까지만 무료 안내용으로 대조한다.
    replaced = [row for row in history.get(REPLACED, []) if row[EXPIRES] > now]
    if replaced:
        history[REPLACED] = replaced
    else:
        history.pop(REPLACED, None)
    movement = monster.get(MOVEMENT, {})
    fixed = movement.get(MOVEMENT_MODE) != ROAM
    cell = None
    if fixed and now >= history.get(REFRESH, 0):
        history[REFRESH] = now + LIFETIME
        cell = habitat_cell(field, monster[POSITION])
    elif not fixed and origin != monster[POSITION] and eligible(field, origin):
        cell = origin
    if cell:
        history[SEQUENCE] += 1
        trace = dict(sequence=history[SEQUENCE], position=cell.copy(), createdAt=now,
                     expiresAt=min(now + LIFETIME, end), fixed=fixed,
                     direction=facing_toward(cell, monster[POSITION]), speciesId=kind,
                     traceKind=TRACE_KINDS.get(kind, FOOTPRINT),
                     groupMinimum=group_minimum(world, field, cell, kind))
        limit = 1 if fixed else retention(movement[INTERVAL])
        updated = history[TRACES] + [trace]
        for old in updated[:-limit]:
            history.setdefault(REPLACED, []).append({key: old[key] for key in (SEQUENCE, POSITION, EXPIRES)})
        history[TRACES] = updated[-limit:]
    if history == previous:
        return False
    monster[HISTORY] = history
    return True


def advance(world, field, now):
    """한 틱의 이동이 끝난 시점에 같은 채널의 생존 개체 규모를 고정한다."""
    if world_channels.SEASON not in world or world_season.END not in world:
        return roam(world, field, now)
    origins = {unit[ID]: unit[POSITION].copy() for unit in world[MONSTERS]}
    changed = roam(world, field, now)
    for unit in world[MONSTERS]:
        changed = refresh(world, field, unit, origins[unit[ID]], now) or changed
    return changed
