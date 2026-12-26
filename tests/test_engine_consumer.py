"""설치된 Wheel만 사용하는 도구에서 격자 이동 판정을 호출할 수 있어야 한다."""

import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

ISOLATED_GRID_CHECK = """
import sys
from slime_engine.terrain import (
    permits_adjacent_step, permits_elevation_change, permits_field_step, resolve_bridge_step, surface_height,
)

board = dict(columns=2, rows=2, blocked=[dict(column=1, row=0)])
start = dict(column=0, row=0)
for x, y, allowed in [(0, 1, True), (1, 0, False), (1, 1, False), (0, 0, False), (-1, 0, False)]:
    if permits_adjacent_step(start, dict(column=x, row=y), board) is not allowed:
        raise AssertionError((x, y, allowed))

middle = dict(column=1, row=0)
bridge = dict(start=start, end=dict(column=2, row=0), elevation=2)
terrain = dict(columns=3, rows=2, terrainMovementVersion=2, bridges=[bridge], elevations=[[2, 0, 2], [0, 0, 0]])
if not permits_field_step(terrain, start, dict(middle, label="deck"), walkable={(1, 0)}):
    raise AssertionError("부가 필드가 있는 상판의 이동 높이가 다릅니다.")
if not resolve_bridge_step(start, middle, terrain):
    raise AssertionError("교량 진입점에서 상판으로 이동할 수 없습니다.")
if resolve_bridge_step(dict(column=1, row=1), middle, terrain):
    raise AssertionError("교량 옆에서 상판으로 진입했습니다.")
if not permits_elevation_change(
    terrain, start, middle, height_at=surface_height, use_ramps=False, coordinates_only=False,
):
    raise AssertionError("상판 대신 교량 아래 지면을 사용했습니다.")
if "app" in sys.modules:
    raise AssertionError("격자 계산이 서버를 불러왔습니다.")
"""


class IndependentEngineTests(TestCase):
    def test_grid_without_server_import_path(self):
        with TemporaryDirectory() as directory:
            subprocess.run([sys.executable, "-I", "-B", "-c", ISOLATED_GRID_CHECK], cwd=directory, check=True)
