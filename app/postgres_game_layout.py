"""기존 월드맵 호출 경로와 기본 시작 지역을 유지한다."""

from slime_engine.layout import AXES as WORLD_LAYOUT_AXIS_DIRECTIONS, layout_regions

ORIGIN_REGION = "meadow"
__all__ = ["WORLD_LAYOUT_AXIS_DIRECTIONS", "calculate_world_map_positions"]


def calculate_world_map_positions(current_map_definitions, current_origin_identifier=ORIGIN_REGION):
    return layout_regions(current_map_definitions, current_origin_identifier)
