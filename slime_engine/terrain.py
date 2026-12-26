"""격자와 교량의 이동 경계. 맵별 비용·점유·버전 선택은 호출자가 담당한다."""

from .geometry import BLOCKED, COLUMN, COLUMNS, END, ROW, ROWS, START, grid_distance, point

BRIDGES = "bridges"
ELEVATION = "elevation"
ELEVATIONS = "elevations"
RAMPS = "ramps"


def contains(surface: dict, cell: dict) -> bool:
    return 0 <= cell[COLUMN] < surface[COLUMNS] and 0 <= cell[ROW] < surface[ROWS]


def permits_adjacent_step(start: dict, end: dict, surface: dict) -> bool:
    return (
        grid_distance(start, end) == 1
        and contains(surface, start)
        and contains(surface, end)
        and end not in surface.get(BLOCKED, [])
    )


def enumerate_bridge_cells(current_bridge_record: dict) -> list[dict]:
    """검증된 직선 교량의 양 끝을 포함해 시작점 순서대로 나열한다."""
    x, y = point(current_bridge_record[START])
    end_x, end_y = point(current_bridge_record[END])
    dx = (end_x > x) - (end_x < x)
    dy = (end_y > y) - (end_y < y)
    length = abs(end_x - x) + abs(end_y - y)
    return [dict(column=x + i * dx, row=y + i * dy) for i in range(length + 1)]


def find_bridge_surface(current_cell_position: dict, current_map_definition: dict):
    for bridge in current_map_definition.get(BRIDGES, []):
        if current_cell_position in enumerate_bridge_cells(bridge)[1:-1]:
            return bridge
    return None


def permits_bridge_edge(start: dict, end: dict, cells: list[dict]) -> bool:
    """상판 내부를 지나는 간선은 양쪽 모두 같은 교량에 있어야 한다."""
    if start in cells[1:-1] or end in cells[1:-1]:
        return start in cells and end in cells
    return True


def resolve_bridge_step(current_start_cell, current_end_cell, current_map_definition):
    for pos in (current_start_cell, current_end_cell):
        bridge = find_bridge_surface(pos, current_map_definition)
        if bridge and not permits_bridge_edge(
            current_start_cell, current_end_cell, enumerate_bridge_cells(bridge)
        ):
            return False
    return True


def surface_height(terrain: dict, pos: dict) -> int:
    bridge = find_bridge_surface(pos, terrain)
    if bridge:
        return bridge[ELEVATION]
    return terrain[ELEVATIONS][pos[ROW]][pos[COLUMN]] if ELEVATIONS in terrain else 0


def adjacent_height_step(start: dict, end: dict, heights: list) -> bool:
    """고도표에서 상하좌우 한 칸이고 높이 차가 한 단계 이내인지 판정한다."""
    return (
        grid_distance(start, end) == 1
        and abs(heights[start[ROW]][start[COLUMN]] - heights[end[ROW]][end[COLUMN]]) <= 1
    )
