"""공개 배포본의 엔진과 기존 Python 호출 경로를 검사한다."""

from pathlib import Path
from shutil import copyfile, copytree
from tempfile import TemporaryDirectory
from unittest import TestCase

from app.domain import battle_footprint, rewards
from scripts.verify_engine import LOCK, PACKAGE, ROOT, verify
from slime_core import battle_footprint as legacy_footprint
from slime_core import movement, rewards as legacy_rewards
from slime_engine import geometry, terrain


class EnginePackageTests(TestCase):
    def test_pinned_snapshot(self):
        verify(ROOT)

    def test_changed_snapshot_is_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            copyfile(ROOT / LOCK, root / LOCK)
            package = copytree(ROOT / PACKAGE, root / PACKAGE)
            (package / "geometry.py").write_text("", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "geometry.py"):
                verify(root)

    def test_compatibility_imports(self):
        self.assertIs(movement.grid_distance, geometry.grid_distance)
        self.assertIs(movement.permits_adjacent_step, terrain.permits_adjacent_step)
        self.assertIs(legacy_footprint.battle_unit_cells, battle_footprint.battle_unit_cells)
        self.assertIs(legacy_rewards.apply_currency_reward, rewards.apply_currency_reward)

    def test_legacy_display_accepts_unregistered_sizes(self):
        board = dict(columns=3, rows=3)
        position = dict(column=1, row=1)
        for size in ("unknown", ["unknown"]):
            with self.subTest(size=size):
                cells = legacy_footprint.battle_unit_cells(dict(sizeClass=size), position, board)
                self.assertEqual(cells, {(1, 1)})
