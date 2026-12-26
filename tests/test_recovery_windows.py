"""분당 회복을 저장할 때 경계 시각, 대기 해제와 중복 정산을 확인한다."""

from unittest import TestCase
from unittest.mock import Mock

from app.application.battle_turn import recover_defeated
from app.postgres_game_loan_presence import recover_loans
from app.player_rest import settle


class RecoveryWindowTests(TestCase):
    def test_defeat_retries_keep_seconds_until_half_health(self):
        data = dict(hp=3, attributes=dict(body=1), soloRecoveryAt=0.25, healthRecoveryPending=True, version=1)
        db = Mock()
        db.execute.return_value.fetchall.return_value = [dict(id=1, data=data)]
        self.assertTrue(recover_defeated(db, 1, 119))
        self.assertEqual((data["hp"], data["soloRecoveryAt"], data["version"]), (4, 60.25, 2))
        self.assertFalse(recover_defeated(db, 1, 120))
        self.assertTrue(recover_defeated(db, 1, 120.25))
        self.assertEqual((data["hp"], data["version"]), (5, 3))
        self.assertFalse(data["healthRecoveryPending"])
        self.assertNotIn("soloRecoveryAt", data)

    def test_loans_use_latest_start_and_skip_field_rest(self):
        health = dict(hp=4, attributes=dict(body=1), healthLogoutAt=10, healthBattleEndedAt=30,
                      healthRecoveryPending=True)
        resting = dict(health, fieldRestSettledAt=0)
        db = Mock()
        db.execute.return_value.fetchall.return_value = [
            dict(id=1, started_at=20, health_state=health),
            dict(id=2, started_at=20, health_state=resting),
        ]
        recover_loans(db, 1, 0, 89)
        self.assertEqual(db.execute.call_count, 1)
        recover_loans(db, 1, 0, 90)
        self.assertEqual(db.execute.call_count, 3)
        self.assertEqual((health["hp"], health["version"]), (5, 1))
        self.assertFalse(health["healthRecoveryPending"])
        self.assertNotIn("healthLogoutAt", health)
        self.assertEqual(resting["hp"], 4)

    def test_battle_ends_rest_without_applying_elapsed_minutes(self):
        data = dict(fieldRestSettledAt=0, battleId=1, mode="FIELD", hp=1)
        self.assertTrue(settle(dict(data=data, seen=120), {}, 120))
        self.assertEqual(data["hp"], 1)
        self.assertNotIn("fieldRestSettledAt", data)
