"""필드 배치와 전투 이동에서 공유하는 지형 정책."""

from slime_engine.geometry import distance, point, square_cells

from .battle_footprint import HUGE, LARGE
from .vitality import SAFE_RADIUS, START_POINT

TERRAIN = "terrain"
ROAD = "road"
MOVEMENT_VERSION = "terrainMovementVersion"
RAMP_MOVEMENT = 1
HEIGHT_MOVEMENT = 2


def overlaps_safe_zone(position: dict, size: str, terrain: dict, spawn: dict) -> bool:
    """대형 이상은 경계에서 보정한 네 칸 중 한 칸만 안전 반경에 닿아도 배치할 수 없다."""
    width = 2 if size in (LARGE, HUGE) else 1
    cells = square_cells(position, terrain, width)
    center = point(spawn[START_POINT])
    return any(distance(cell, center) <= spawn[SAFE_RADIUS] for cell in cells)
