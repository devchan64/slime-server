"""설치된 Wheel만 사용하는 도구에서 격자 이동 판정을 호출할 수 있어야 한다."""

import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

ISOLATED_GRID_CHECK = """
import sys
from slime_engine.terrain import permits_adjacent_step

board = dict(columns=2, rows=2, blocked=[dict(column=1, row=0)])
start = dict(column=0, row=0)
for x, y, allowed in [(0, 1, True), (1, 0, False), (1, 1, False), (0, 0, False), (-1, 0, False)]:
    if permits_adjacent_step(start, dict(column=x, row=y), board) is not allowed:
        raise AssertionError((x, y, allowed))
if "app" in sys.modules:
    raise AssertionError("격자 계산이 서버를 불러왔습니다.")
"""


class IndependentEngineTests(TestCase):
    def test_grid_without_server_import_path(self):
        with TemporaryDirectory() as directory:
            subprocess.run([sys.executable, "-I", "-B", "-c", ISOLATED_GRID_CHECK], cwd=directory, check=True)
