"""필드 배치와 전투 이동에서 공유하는 지형 정책."""

from slime_engine.battlefield import ROAD as ROAD, TERRAIN as TERRAIN
from slime_engine.bridges import validate_field_bridges
from slime_engine.geometry import COLUMNS, ROWS, distance, point, square_cells
from slime_engine.terrain import (
    ELEVATIONS, HEIGHT_MOVEMENT as HEIGHT_MOVEMENT, MOVEMENT_VERSION as MOVEMENT_VERSION,
    RAMP_MOVEMENT as RAMP_MOVEMENT, elevation_grid, field_elevations,
)

from slime_engine.units import footprint_width
from .vitality import SAFE_RADIUS, START_POINT


def field_terrain_for_movement(source: dict) -> dict:
    """잠금 원본을 보존한다. 고도 이동 필드만 엄격히 검사하고 이전 버전은 고도표 생략을 유지한다."""
    terrain = source.copy()
    if source.get(MOVEMENT_VERSION) == HEIGHT_MOVEMENT:
        terrain[ELEVATIONS] = field_elevations(source)
        validate_field_bridges(terrain)
    elif ELEVATIONS in source:
        terrain[ELEVATIONS] = elevation_grid(source, source[COLUMNS], source[ROWS])
    return terrain


def overlaps_safe_zone(position: dict, size: str, terrain: dict, spawn: dict) -> bool:
    """대형 이상은 경계에서 보정한 네 칸 중 한 칸만 안전 반경에 닿아도 배치할 수 없다."""
    cells = square_cells(position, terrain, footprint_width(size))
    center = point(spawn[START_POINT])
    return any(distance(cell, center) <= spawn[SAFE_RADIUS] for cell in cells)
