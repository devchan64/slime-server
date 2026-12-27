"""필드 배치와 전투 이동에서 공유하는 지형 정책."""

from slime_engine.battlefield import ROAD as ROAD, TERRAIN as TERRAIN
from slime_engine.bridges import validate_field_bridges
from slime_engine.geometry import COLUMNS, ROWS, square_cells
from slime_engine.terrain_costs import field_tile_at
from slime_engine.units import footprint_width
from slime_engine.field_spawn import overlaps_safe_zone as overlaps_safe_zone
from slime_engine.terrain import (
    ELEVATIONS, HEIGHT_MOVEMENT as HEIGHT_MOVEMENT, MOVEMENT_VERSION as MOVEMENT_VERSION,
    RAMP_MOVEMENT as RAMP_MOVEMENT, elevation_grid, field_elevations,
)

CELLS = "cells"
EDGES = "edges"
SPAWN_CELLS = "spawn_cells"
ROAD_BUFFER = "road_buffer"
LARGE_SPAWN_CELLS = "large_spawn_cells"
ROAD_SURFACES = {ROAD, "dirt-road", "stone-road"}


def field_terrain_for_movement(source: dict) -> dict:
    """잠금 원본을 보존한다. 고도 이동 필드만 엄격히 검사하고 이전 버전은 고도표 생략을 유지한다."""
    terrain = source.copy()
    if source.get(MOVEMENT_VERSION) == HEIGHT_MOVEMENT:
        terrain[ELEVATIONS] = field_elevations(source)
        validate_field_bridges(terrain)
    elif ELEVATIONS in source:
        terrain[ELEVATIONS] = elevation_grid(source, source[COLUMNS], source[ROWS])
    return terrain


def road_buffer(terrain: dict, rows: list[str], codes: dict) -> set[tuple[int, int]]:
    """교량 상판을 포함한 이동 비용 도로와 상하좌우를 보호한다. 결계 스킬 제한은 적용하지 않는다."""
    protected = set()
    for y, row in enumerate(rows):
        for x in range(len(row)):
            tile = field_tile_at(terrain, rows, codes, dict(column=x, row=y))
            if tile in ROAD_SURFACES:
                protected.update(((x, y), (x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)))
    return protected


def large_spawn_cells(cells: set, terrain: dict) -> set[tuple[int, int]]:
    """2×2 점유 영역 전체가 배치 가능한 기준점만 남긴다."""
    return {(x, y) for x, y in cells
            if square_cells(dict(column=x, row=y), terrain, 2) <= cells}


def monster_spawn_cells(field: dict, size: str | None = None) -> set[tuple[int, int]]:
    """이전 필드에서는 출입구를 제외한 배치 칸 또는 전체 통행 칸을 사용한다."""
    cells = field.get(SPAWN_CELLS, field[CELLS])
    if footprint_width(size) == 2:
        return field.get(LARGE_SPAWN_CELLS, cells) & cells
    return cells
