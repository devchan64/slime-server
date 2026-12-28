from types import SimpleNamespace
import unittest

from app.rule_errors import RuleError
from app.story_engine.runtime import Context, Program, StoryEngine, Venue, require_region, validate_request


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.context = Context({"data": {"characterStoryId": "fourth"}})
        self.body = SimpleNamespace(action="next", stepRequestId="16.01")
        self.program = Program(
            "fourth", Venue.FIELD, lambda ctx: ctx.data,
            lambda ctx, body: {"action": body.action},
            lambda data, battle, outcome: {"result": outcome},
        )
        self.engine = StoryEngine([self.program])

    def test_extension_and_duplicate(self):
        self.assertIs(self.engine.project(self.context, Venue.FIELD), self.context.data)
        self.assertEqual(self.engine.execute(self.context, self.body, Venue.FIELD), {"action": "next"})
        self.assertEqual(self.engine.settle(self.context.data, {}, "win"), {"result": "win"})
        with self.assertRaises(ValueError):
            StoryEngine([self.program, self.program])

    def test_closed_contexts(self):
        for state in ({"openWorldOnly": True}, {"storyRegionReview": {"characterStoryId": "fourth"}},
                      {"characterStoryId": "unknown"}):
            data = {**self.context.data, **state}
            ctx = Context({"data": data.copy()})
            self.assertIsNone(self.engine.project(ctx, Venue.FIELD))
            with self.assertRaises(RuleError):
                self.engine.execute(ctx, self.body, Venue.FIELD)
            with self.assertRaises(RuleError):
                self.engine.settle(ctx.data, {}, "win")
            self.assertEqual(ctx.data, data)
        with self.assertRaises(RuleError):
            self.engine.execute(self.context, self.body, Venue.LOBBY)

    def test_request_and_location(self):
        validate_request({"requestId": "16.01"}, self.body)
        for step in (None, {"requestId": "15.12"}, {"requestId": "16.01", "status": "COMPLETED"}):
            with self.assertRaises(RuleError):
                validate_request(step, self.body)
        point = {"column": 15, "row": 14}
        region = {"position": dict(point, mapId="hill")}
        require_region({"position": point}, {"name": "hill"}, region)
        with self.assertRaises(RuleError):
            require_region({"position": point}, {"name": "lake"}, region)
