"""개발 DB를 건드리지 않고 실행 직전 Setup 검사와 엔진 누락 처리를 확인한다."""

from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = Path("scripts/dev_game.sh")
RECORD = Path(".local/dev-game/ready")
INPUTS = ("requirements.txt", "requirements-postgres.txt", "vendor/SHA256SUMS")


class GameSetupTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / LAUNCHER.parent).mkdir()
        (self.root / RECORD.parent).mkdir(parents=True)
        (self.root / ".venv/bin").mkdir(parents=True)
        self.python = self.root / ".venv/bin/python"
        self.python.write_text('#!/bin/sh\nexec "$TEST_PYTHON" "$@"\n')
        self.python.chmod(0o700)
        shutil.copytree(ROOT / "vendor", self.root / "vendor")
        for path in (LAUNCHER, *INPUTS[:2]):
            shutil.copyfile(ROOT / path, self.root / path)
        self.wheel, = (self.root / "vendor").glob("*.whl")
        self.record = self.root / RECORD
        self.record.write_bytes(subprocess.check_output(
            ["sha256sum", *INPUTS, self.wheel.relative_to(self.root)], cwd=self.root,
        ))

    def check_setup(self):
        import os
        return subprocess.run(["bash", LAUNCHER, "check"], cwd=self.root, capture_output=True,
                              env=dict(os.environ, TEST_PYTHON=sys.executable))

    def test_only_complete_current_record_passes(self):
        result = self.check_setup()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.record.write_bytes(subprocess.check_output(["sha256sum", *INPUTS[:2]], cwd=self.root))
        self.assertNotEqual(self.check_setup().returncode, 0)

    def test_missing_engine_is_rejected_even_with_current_record(self):
        self.python.write_text('#!/bin/sh\nexec "$TEST_PYTHON" -I -S "$@"\n')
        self.assertNotEqual(self.check_setup().returncode, 0)

    def test_wheel_change_invalidates_record(self):
        self.wheel.write_bytes(b"changed")
        self.assertNotEqual(self.check_setup().returncode, 0)

    def test_check_distinguishes_stale_record_from_engine_mismatch(self):
        self.record.write_bytes(b"old")
        result = self.check_setup()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("엔진 검증은 통과".encode(), result.stderr)
        self.assertEqual(self.record.read_bytes(), b"old")

    def test_wrong_pin_stops_setup_before_pip_or_database(self):
        (self.record.parent / "admin").write_text("fixture")
        (self.root / INPUTS[0]).write_text("./vendor/slime_engine-0.0.1-py3-none-any.whl\n")
        self.python.write_text('#!/bin/sh\necho UNEXPECTED >&2\nexit 99\n')
        before = self.record.read_bytes()
        result = subprocess.run(["bash", LAUNCHER, "setup"], cwd=self.root, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("엔진 경로".encode(), result.stderr)
        self.assertNotIn(b"UNEXPECTED", result.stderr)
        self.assertEqual(self.record.read_bytes(), before)
