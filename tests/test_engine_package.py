"""공개 배포본의 엔진과 기존 Python 호출 경로를 검사한다."""

from hashlib import sha256
from importlib.metadata import distribution
from pathlib import Path
from zipfile import ZipFile
from unittest import TestCase

import slime_engine

from app.domain import battle_footprint, rewards
from slime_core import battle_footprint as legacy_footprint
from slime_core import movement, rewards as legacy_rewards
from slime_engine import geometry, terrain


ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "vendor"
PACKAGE = "slime_engine"
DISTRIBUTION = "slime-engine"
CHECKSUMS = VENDOR / "SHA256SUMS"
REQUIREMENTS = ROOT / "requirements.txt"


class EnginePackageTests(TestCase):
    def test_only_pinned_wheel_is_distributed(self):
        digest, filename = CHECKSUMS.read_text(encoding="ascii").split()
        wheel = VENDOR / filename
        self.assertEqual(list(VENDOR.glob("*.whl")), [wheel])
        self.assertEqual(sha256(wheel.read_bytes()).hexdigest(), digest)
        self.assertIn(f"./vendor/{filename}", REQUIREMENTS.read_text().splitlines())
        self.assertFalse(list((ROOT / PACKAGE).rglob("*.py")))

    def test_imports_match_installed_wheel(self):
        installed = distribution(DISTRIBUTION)
        self.assertEqual(slime_engine.__version__, installed.version)
        directory = installed.locate_file(PACKAGE).resolve()
        self.assertEqual(Path(slime_engine.__file__).resolve().parent, directory)
        wheel = VENDOR / f"{PACKAGE}-{installed.version}-py3-none-any.whl"
        with ZipFile(wheel) as archive:
            sources = {name for name in archive.namelist() if name.endswith(".py")}
            self.assertIn("slime_engine/__init__.py", sources)
            actual = {path.relative_to(directory.parent).as_posix() for path in directory.rglob("*.py")}
            self.assertEqual(actual, sources)
            for name in sources:
                self.assertEqual(installed.locate_file(name).read_bytes(), archive.read(name), name)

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
