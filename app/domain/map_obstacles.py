"""도시와 필드에서 같은 텍스처의 통행 차단 규칙을 적용한다."""

from slime_engine.billboard import FOOTPRINT_COLUMNS, FOOTPRINT_ROWS, POSITION, blocked_cells
from slime_engine.geometry import center_row_edge

OBJECTS = "objects"
CENTER_BARRIER_SIZE = (3, 2)
TEXTURE = "textureKey"


def _attributes(obj: dict, properties: dict) -> dict:
    """텍스처 등록값이 개별 오브젝트의 속성보다 우선한다."""
    return obj | properties.get(obj.get(TEXTURE), {})


def object_obstacles(obj: dict, properties: dict):
    yield from blocked_cells(obj, _attributes(obj, properties))


def field_blocked_edges(objects: list[dict], properties: dict) -> set[frozenset[tuple[int, int]]]:
    """필드의 3×2 오브젝트는 셀 차단 여부와 무관하게 가운데 통로를 양방향 막는다."""
    edges = set()
    for obj in objects:
        attrs = _attributes(obj, properties)
        if (attrs.get(FOOTPRINT_COLUMNS), attrs.get(FOOTPRINT_ROWS)) == CENTER_BARRIER_SIZE:
            edges.add(frozenset(center_row_edge(obj[POSITION], *CENTER_BARRIER_SIZE)))
    return edges
