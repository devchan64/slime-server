"""논리 방향은 화면 회전 전의 격자 좌표로 결정한다."""

from .geometry import COLUMN, ROW, grid_distance

RIGHT = "column_positive"
LEFT = "column_negative"
DOWN = "row_positive"
UP = "row_negative"
FACING_VECTORS = {RIGHT: (1, 0), LEFT: (-1, 0), DOWN: (0, 1), UP: (0, -1)}
DEFAULT_FACING = DOWN


def facing_toward(origin: dict, target: dict, previous: str = DEFAULT_FACING) -> str:
    """정지하면 이전 방향, 대각선에서 두 축의 변화가 같으면 열 방향을 선택한다."""
    if type(previous) is not str or previous not in FACING_VECTORS:
        raise ValueError("지원하지 않는 전투 논리 방향입니다.")
    for cell in (origin, target):
        if (
            type(cell) is not dict
            or set(cell) != {COLUMN, ROW}
            or any(type(v) is not int for v in cell.values())
        ):
            raise ValueError("전투 방향 계산에는 정수 column/row 좌표가 필요합니다.")
    dc = target[COLUMN] - origin[COLUMN]
    dr = target[ROW] - origin[ROW]
    if not dc and not dr:
        return previous
    if abs(dc) >= abs(dr):
        return RIGHT if dc > 0 else LEFT
    return DOWN if dr > 0 else UP


def movement_facings(origin: dict, route: list[dict]) -> list[str]:
    facings = []
    for target in route:
        if grid_distance(origin, target) != 1:
            raise ValueError("이동 방향 기록에는 인접한 실제 경로가 필요합니다.")
        facings.append(facing_toward(origin, target))
        origin = target
    if not facings:
        raise ValueError("이동 방향 기록의 경로가 비어 있습니다.")
    return facings
