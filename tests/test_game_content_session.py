"""독립 파일 핸들로 동시 실행 및 마지막 종료 후 판본 전환을 검증한다."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from app.game_map_session import join_content_session


class ContentSessionTests(TestCase):
    def test_conflict_keeps_existing_generation_until_last_exit(self):
        cache = Path(self.enterContext(TemporaryDirectory()))
        with join_content_session(cache, "a"*64, 27) as first:
            second = self.enterContext(join_content_session(cache, "a"*64, 27))
            with self.assertRaisesRegex(ValueError, "worker"):
                join_content_session(cache, "b"*64, 27)
            self.assertFalse(first.closed)
        with self.assertRaisesRegex(ValueError, "worker"):
            join_content_session(cache, "b"*64, 27)
        with self.assertRaisesRegex(ValueError, "worker"):
            join_content_session(cache, "a"*64, 26)
        second.close()
        with join_content_session(cache, "b"*64, 27) as fresh:
            self.assertFalse(fresh.closed)
