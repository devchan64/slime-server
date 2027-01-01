"""계정 잠금 대기 만료 시 발급을 롤백하고 다음 요청에서만 새 티켓을 반환한다."""

from unittest import TestCase
from unittest.mock import patch

from fastapi import Response
from psycopg.errors import LockNotAvailable

from app import postgres_game_stream as api
from app.rule_errors import RuleError


class StreamTicketLockTests(TestCase):
    def test_timeout_rolls_back_before_retry(self):
        with patch.object(api, "connect") as connect, patch.object(api.stream_tickets, "issue_ticket") as issue:
            issue.side_effect = [LockNotAvailable(), None]
            with self.assertRaises(RuleError) as caught:
                api.ticket(Response(), token="session")
            self.assertEqual((caught.exception.status, caught.exception.code), (409, "STATE_CHANGED"))
            self.assertIs(connect.return_value.__exit__.call_args.args[0], LockNotAvailable)
            issue.assert_called_once()

            response = Response()
            result = api.ticket(response, token="session")
            self.assertEqual(connect.call_count, 2)
            self.assertEqual(result["ticket"], issue.call_args.args[2])
            self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_authentication_error_keeps_its_status(self):
        denied = RuleError("UNAUTHORIZED", "인증 실패", status=401)
        with patch.object(api, "connect"), patch.object(api.stream_tickets, "issue_ticket", side_effect=denied):
            with self.assertRaises(RuleError) as caught:
                api.ticket(Response(), token="expired")
            self.assertIs(caught.exception, denied)


class SessionContentionTests(TestCase):
    def test_notification_lock_failure_rolls_back_and_next_poll_succeeds(self):
        from app import postgres_game_message_api as messages
        from app.application import direct_messages as sessions

        with patch.object(sessions, "connect") as connect, \
                patch.object(sessions, "lock_session", side_effect=[LockNotAvailable(), {"user_id": 1}]), \
                patch.object(sessions, "selected_roster", return_value=(None, {"active": False, "id": 2}, None)), \
                patch.object(messages.message_queries, "read_direct_message_notifications", return_value={"count": 3}) as read:
            with self.assertRaises(RuleError) as caught:
                messages.read_direct_message_notifications("session")
            self.assertEqual((caught.exception.status, caught.exception.code), (503, "PLAYER_BUSY"))
            self.assertIs(connect.return_value.__exit__.call_args.args[0], LockNotAvailable)
            read.assert_not_called()
            self.assertEqual(messages.read_direct_message_notifications("session"), {"count": 3})

    def test_authentication_contention_preserves_unauthorized_contract(self):
        from fastapi.testclient import TestClient
        from app import postgres_auth_api as auth

        client = TestClient(auth.create_auth_api())
        with patch.object(auth, "connect") as connect, patch.object(auth, "authenticate", side_effect=LockNotAvailable()):
            response = client.post("/v1/auth/session", headers={"Authorization": "Bearer sample"})
            self.assertEqual((response.status_code, response.json()["code"]), (503, "PLAYER_BUSY"))
            self.assertIs(connect.return_value.__exit__.call_args.args[0], LockNotAvailable)
            self.assertEqual(client.post("/v1/auth/session").status_code, 401)
