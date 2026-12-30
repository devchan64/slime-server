"""패배 직후 필드 휴식과 채널 정산의 실행 순서를 바꿔도 같은 분을 공유한다."""
from unittest import TestCase
from unittest.mock import Mock

from app.application.battle_turn import recover_defeated
from app.application.player_view import field_rest_preview
from app.postgres_game_recovery import rest, settle


class DefeatFieldRestTests(TestCase):
    def setUp(self):
        self.field = dict(spawn=dict(startPoint=dict(column=0, row=0), safeRadius=1))
        self.fields = dict(home=self.field)
        self.data = dict(hp=0, attributes=dict(body=7), version=1, mode="FIELD",
                         position=dict(column=3, row=3), lastMapId="home",
                         soloRecoveryAt=0, healthRecoveryPending=True)
        self.player = dict(id=1, channel=1, seen=240, data=self.data)
        self.db = Mock()
        self.db.execute.return_value.fetchone.return_value = dict(status="OPEN")
        self.db.execute.return_value.fetchall.return_value = [self.player]

    def test_same_rate_preserves_partial_minute_and_unlocks_at_half(self):
        rest(self.db, self.player, self.fields, 30, True)
        for now, hp in [(59, 0), (60, 7), (119, 7), (120, 14), (180, 21)]:
            if now == 120:
                settle(self.player, self.fields, now)
            recover_defeated(self.db, 1, now, self.field)
            settle(self.player, self.fields, now)
            preview = field_rest_preview(self.data, self.fields, current_map_id="home")
            self.assertEqual(preview["nextRecoveryAt"], (now // 60 + 1) * 60)
            self.assertEqual(self.data["hp"], hp)
            self.assertEqual(self.data["healthRecoveryPending"], hp < 20)
        self.assertNotIn("soloRecoveryAt", self.data)

    def test_rest_stop_retains_last_settlement(self):
        rest(self.db, self.player, self.fields, 30, True)
        settle(self.player, self.fields, 65)
        rest(self.db, self.player, self.fields, 70, False)
        recover_defeated(self.db, 1, 119, self.field)
        self.assertEqual(self.data["hp"], 7)
        recover_defeated(self.db, 1, 120, self.field)
        self.assertEqual(self.data["hp"], 14)

    def test_safe_zone_does_not_double_prior_elapsed_seconds(self):
        self.data["position"] = dict(column=0, row=0)
        rest(self.db, self.player, self.fields, 30, True)
        recover_defeated(self.db, 1, 60, self.field)
        self.assertEqual(self.data["hp"], 0)
        recover_defeated(self.db, 1, 90, self.field)
        self.assertEqual(self.data["hp"], 14)

    def test_legacy_rest_does_not_repeat_an_already_paid_minute(self):
        self.data.update(fieldRestStartedAt=30, fieldRestSettledAt=30, soloRecoveryAt=60, hp=7)
        self.assertTrue(settle(self.player, self.fields, 90))
        self.assertEqual(self.data["hp"], 7)
        self.assertEqual(self.data["fieldRestSettledAt"], 60)
        recover_defeated(self.db, 1, 120, self.field)
        self.assertEqual(self.data["hp"], 14)
