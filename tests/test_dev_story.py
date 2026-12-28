"""게임 그래프의 명령과 편집기의 표시 문구를 분리한다."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from app import dev_story


class DevStoryTests(TestCase):
    def test_never_reads_drafts_outside_local_database(self):
        db = Mock()
        db.info = SimpleNamespace(host="127.0.0.1", port=15433, dbname="slime_dev", user="slime_dev_api")
        with patch.dict("os.environ", APP_ENV="service"):
            self.assertIsNone(dev_story.current_copy(db, "sample", "line", "say"))
        db.info.dbname = "sample"
        with patch.dict("os.environ", APP_ENV="dev"):
            self.assertIsNone(dev_story.current_copy(db, "sample", "line", "say"))
        db.execute.assert_not_called()

    def test_projection_preserves_action_and_choices(self):
        view = dict(requestId="sample:1", options=[dict(id="go", label="before")])
        row = dict(title="title", turns=[], step=dict(op="choice", options=[
            dict(id="new", label="hidden"), dict(id="go", label="after", next="changed")]))
        self.assertEqual(dev_story.apply_copy(view, [{"text": "removed"}], row), [])
        self.assertEqual(view, dict(requestId="sample:1", title="title", options=[dict(id="go", label="after")]))

    def test_no_cache_between_reads_and_no_command_substitution(self):
        db = Mock()
        db.info = SimpleNamespace(host="127.0.0.1", port=15433, dbname="slime_dev", user="slime_dev_api")
        db.execute.return_value.fetchone.side_effect = [
            dict(title="a", step=dict(op="say", text=text, actor="A"), turns=[])
            for text in ("before", "after")] + [dict(step=dict(op="battle"))]
        with patch.dict("os.environ", APP_ENV="dev"), patch.object(dev_story, "ENABLED") as enabled:
            enabled.is_file.return_value = True
            for expected in ("before", "after"):
                row = dev_story.current_copy(db, "sample", "line", "say")
                view = dict(requestId="sample:1")
                dev_story.apply_copy(view, [], row)
                self.assertEqual(view["text"], expected)
                self.assertEqual(view["requestId"], "sample:1")
            self.assertIsNone(dev_story.current_copy(db, "sample", "line", "say"))

    def test_preview_never_queries_non_development_accounts(self):
        db = Mock()
        with patch.dict("os.environ", APP_ENV="service"):
            self.assertEqual(dev_story.preview_copies(db), {})
        db.execute.assert_not_called()
