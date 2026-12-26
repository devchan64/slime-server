"""도시와 필드에서 같은 텍스처의 통행 차단 규칙을 적용한다."""

from slime_engine.geometry import rectangle_cells

POSITION = "position"
TEXTURE = "textureKey"
BLOCKS_MOVEMENT = "billboardBlocksMovement"
FOOTPRINT_COLUMNS = "groundFootprintColumns"
FOOTPRINT_ROWS = "groundFootprintRows"


def object_obstacles(obj: dict, properties: dict):
    """텍스처 등록값이 개별 오브젝트의 속성보다 우선한다."""
    attrs = obj | properties.get(obj.get(TEXTURE), {})
    if attrs.get(BLOCKS_MOVEMENT):
        yield from rectangle_cells(obj[POSITION], attrs[FOOTPRINT_COLUMNS], attrs[FOOTPRINT_ROWS])
