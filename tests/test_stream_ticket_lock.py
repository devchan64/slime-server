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
