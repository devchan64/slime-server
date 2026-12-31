"""공개 필드와 필드 휴식 표시가 저장 원본에 미치는 영향을 확인한다."""

from copy import deepcopy
from unittest import TestCase

from app.application.player_view import field_rest_preview, public_player_fields, reserved_field_room_ready


class PlayerViewTests(TestCase):
    def test_only_present_public_fields_are_copied(self):
        data = dict(name="가람", hp=0, healthRecoveryPending=False, internalOnly=True)
        self.assertEqual(public_player_fields(data), dict(name="가람", hp=0, healthRecoveryPending=False))

    def test_zero_timestamp_and_last_field_are_preserved_without_settlement(self):
        fields = dict(home=dict(spawn=dict(startPoint=dict(column=0, row=0), safeRadius=1)))
        data = dict(fieldRestStartedAt=0, fieldRestSettledAt=0, townRecoveryMapId="home",
                    lastMapId="home", position=dict(column=0, row=1), attributes=dict(body=1))
        original = deepcopy(data)
        self.assertEqual(
            field_rest_preview(data, fields, current_map_id="away"),
            dict(active=True, automatic=True, startedAt=0, nextRecoveryAt=60, recoveryPerMinute=2),
        )
        self.assertEqual(data, original)

    def test_missing_last_map_uses_current_field_but_unknown_map_does_not(self):
        fields = dict(home=dict(spawn=dict(startPoint=dict(column=0, row=0), safeRadius=1)))
        data = dict(position=dict(column=0, row=2), attributes=dict(body=1))
        self.assertEqual(field_rest_preview(data, fields, current_map_id="home")["recoveryPerMinute"], 1)
        data["lastMapId"] = "unknown"
        self.assertEqual(
            field_rest_preview(data, fields, current_map_id="home"),
            dict(active=False, automatic=False, startedAt=None, nextRecoveryAt=None),
        )


class ReservationRoomTest(TestCase):
    def test_only_reserved_party_members_can_respond(self):
        party = dict(id="p", leader="a", members=["b","a"])
        reservation = dict(id="r", partyId="p", members=["a","b"], ready=["a"])
        for member in party["members"]:
            player = dict(id=member, data=dict(mode="RESERVED"))
            self.assertTrue(reserved_field_room_ready(player, party, reservation))
            for change in [dict(id=""),dict(partyId="other"),dict(members=["b","a"]),
                           dict(members=["a","a"]),dict(ready=["b"]),dict(ready=["a","other"])]:
                self.assertFalse(reserved_field_room_ready(player, party, reservation | change))
            self.assertFalse(reserved_field_room_ready(player, None, reservation))
            self.assertFalse(reserved_field_room_ready(player, party, None))
        self.assertFalse(reserved_field_room_ready(dict(id="c",data=dict(mode="RESERVED")),party,reservation))
        self.assertFalse(reserved_field_room_ready(dict(id="a",data=dict(mode="AWAY")),party,reservation))

    def test_leader_first_preserves_invitation_order(self):
        party = dict(id="p", leader="a", members=["c", "a", "b"])
        reservation = dict(id="r", partyId="p", members=["a", "c", "b"], ready=["a", "b"])
        for member in party["members"]:
            player = dict(id=member, data=dict(mode="RESERVED"))
            self.assertTrue(reserved_field_room_ready(player, party, reservation))
            for members in [["a", "b", "c"], ["a", "b"], ["a", "c", "d"]]:
                self.assertFalse(reserved_field_room_ready(player, party, reservation | dict(members=members)))
