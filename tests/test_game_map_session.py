"""실제 서비스 대신 표준 입력을 기다리는 두 프로세스로 판본 수명을 검사한다."""
import hashlib
import os
import select
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from app.map_asset_source import MAP_DIRECTORY, MAP_LOCK_NAME, REVIEW_ENV
from app.review_maps import prepare_snapshot

FIELD = "field.yaml"
ARENA = "arena.yaml"
START = """
import sys
from pathlib import Path
from app.game_map_session import launch
launch(["-c", sys.argv[1]], *map(Path, sys.argv[2:]))
"""
PLAYER = """
from app.content_release import release_source
from app.map_asset_source import MAP_LOCK_NAME, read_verified_map_source_document as read
from app.map_asset_source import open_verified_map_read_snapshot
import sys
lock = release_source(MAP_LOCK_NAME)
expected = lock.read_bytes()
for command in sys.stdin:
    with open_verified_map_read_snapshot() as snapshot:
        assert snapshot[1] == expected
        print(lock.parent.name, read("field.yaml")["step"], read("arena.yaml")["board"], flush=True)
"""


class GameMapSessionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cache = self.root / "session"
        self.source = self.root / MAP_DIRECTORY
        self.source.mkdir(parents=True)
        self.lock = self.root / MAP_LOCK_NAME
        self.first = self.publish(1)

    def publish(self, version):
        lines = ["schema_version: 1", "repository: slime-assets", "files:"]
        for name, key in [(FIELD, "step"), (ARENA, "board")]:
            path = self.source / name
            path.write_text(f"{key}: {version}")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            lines.extend([f"- path: assets/maps/{name}", f"  sha256: {digest}"])
        self.lock.write_text("\n".join(lines))
        return hashlib.sha256(self.lock.read_bytes()).hexdigest()

    def start(self, requested=None):
        env = os.environ.copy()
        env.pop(REVIEW_ENV, None)
        if requested:
            env[REVIEW_ENV] = str(requested)
        process = subprocess.Popen(
            [sys.executable, "-c", START, PLAYER, self.cache, self.source, self.lock],
            env=env, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.addCleanup(self.stop, process)
        return process

    def stop(self, process):
        if process.stdin.closed:
            return
        try:
            process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise

    def check_inputs(self, process, digest, version):
        process.stdin.write("read\n")
        process.stdin.flush()
        self.assertTrue(select.select([process.stdout], [], [], 10)[0], "판본 선택 시간 초과")
        line = process.stdout.readline()
        self.assertEqual(line.split(), [digest, str(version), str(version)],
                         process.stderr.read() if not line else line)

    def test_join_during_publish_and_switch_after_last_exit(self):
        worker = self.start()
        self.check_inputs(worker, self.first, 1)
        (self.source / FIELD).write_text("step: 2")
        api = self.start()
        self.check_inputs(api, self.first, 1)
        second = self.publish(2)
        self.check_inputs(worker, self.first, 1)
        self.check_inputs(api, self.first, 1)
        self.stop(worker)
        replacement = self.start()
        self.check_inputs(replacement, self.first, 1)
        self.stop(api)
        self.stop(replacement)
        self.check_inputs(self.start(), second, 2)

    def test_conflicting_review_snapshot_is_rejected(self):
        api = self.start()
        self.check_inputs(api, self.first, 1)
        self.publish(2)
        other = prepare_snapshot(self.source, self.lock, self.root / "review")
        worker = self.start(other)
        _, error = worker.communicate(timeout=10)
        self.assertNotEqual(worker.returncode, 0)
        self.assertIn("판본이 다릅니다", error)
        self.check_inputs(api, self.first, 1)

    def test_bad_candidate_cannot_replace_verified_copy(self):
        api = self.start()
        self.check_inputs(api, self.first, 1)
        self.stop(api)
        self.publish(2)
        (self.source / ARENA).write_text("board: 3")
        rejected = self.start()
        _, error = rejected.communicate(timeout=10)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("해시 불일치", error)
        self.check_inputs(self.start(self.cache / self.first), self.first, 1)

    def test_simultaneous_start_and_corrupt_cache(self):
        api, worker = self.start(), self.start()
        for process in (api, worker):
            self.check_inputs(process, self.first, 1)
        (self.cache / self.first / MAP_DIRECTORY / FIELD).write_text("step: 9")
        rejected = self.start()
        _, error = rejected.communicate(timeout=10)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("해시 불일치", error)
        _, error = api.communicate("read\n", timeout=10)
        self.assertNotEqual(api.returncode, 0)
        self.assertIn("해시 불일치", error)
