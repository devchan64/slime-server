"""필드 배치와 전투 이동에서 공유하는 지형 정책."""

from slime_engine.battlefield import ROAD as ROAD, TERRAIN as TERRAIN
from slime_engine.bridges import validate_field_bridges
from slime_engine.geometry import COLUMNS, ROWS
from slime_engine.field_spawn import overlaps_safe_zone as overlaps_safe_zone
from slime_engine.terrain import (
    ELEVATIONS, HEIGHT_MOVEMENT as HEIGHT_MOVEMENT, MOVEMENT_VERSION as MOVEMENT_VERSION,
    RAMP_MOVEMENT as RAMP_MOVEMENT, elevation_grid, field_elevations,
)

CELLS = "cells"
EDGES = "edges"
SPAWN_CELLS = "spawn_cells"


def field_terrain_for_movement(source: dict) -> dict:
    """잠금 원본을 보존한다. 고도 이동 필드만 엄격히 검사하고 이전 버전은 고도표 생략을 유지한다."""
    terrain = source.copy()
    if source.get(MOVEMENT_VERSION) == HEIGHT_MOVEMENT:
        terrain[ELEVATIONS] = field_elevations(source)
        validate_field_bridges(terrain)
    elif ELEVATIONS in source:
        terrain[ELEVATIONS] = elevation_grid(source, source[COLUMNS], source[ROWS])
    return terrain


def monster_spawn_cells(field: dict) -> set[tuple[int, int]]:
    """출입구를 제외한 배치 칸을 읽는다. 이전 필드는 전체 통행 칸을 사용한다."""
    return field.get(SPAWN_CELLS, field[CELLS])
