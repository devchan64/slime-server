import unittest
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient

from app import postgres_game_api as game


class ApiReadinessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(game.create_game_api())
        cls.addClassCleanup(cls.client.close)

    def check_status(self, expected):
        response = self.client.get("/readyz")
        self.assertEqual(response.status_code, expected)
        self.assertEqual(response.json(), {"ok": expected == 200})
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    @patch.object(game, "connect")
    @patch.object(game, "read_worker_configuration_status")
    def test_worker_failures_and_recovery(self, read_status, connect):
        read_status.return_value = {"matching": 0, "mismatched": 0}
        with self.assertLogs(game.logger, "WARNING") as logs, patch.object(game, "monotonic") as clock:
            clock.return_value = 0
            self.check_status(503)
            self.check_status(503)
            self.assertEqual(len(logs.output), 1)
            self.assertIn("heartbeat", logs.output[0])
            clock.return_value = 60
            self.check_status(503)
            self.assertEqual(len(logs.output), 2)
            read_status.return_value = {"matching": 1, "mismatched": 2,
                                        "content_mismatches": 2, "schema_mismatches": 1}
            self.check_status(503)
            self.assertIn("content_mismatches=2 schema_mismatches=1", logs.output[2])
            read_status.return_value["mismatched"] = 0
            self.check_status(200)
            read_status.return_value["mismatched"] = 2
            self.check_status(503)
            self.assertEqual(len(logs.output), 4)

    @patch.object(game, "connect")
    def test_connection_errors_hide_details(self, connect):
        for error, expected in [(psycopg.errors.UndefinedTable("secret"), "sqlstate=42P01"),
                                (OSError(2, "secret"), "errno=2"),
                                (KeyError("secret"), "필수 키 누락")]:
            with self.subTest(error=expected), self.assertLogs(game.logger, "WARNING") as logs:
                connect.side_effect = error
                self.check_status(503)
                self.assertIn(expected, logs.output[0])
                self.assertNotIn("secret", logs.output[0])
