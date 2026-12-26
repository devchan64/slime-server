"""저장된 명령과 재전송을 같은 요청으로 인식하기 위한 공개 계약."""

from hashlib import sha256
from unittest import TestCase

from app.postgres_game_items import Command, command_digest


class StoredCommandTests(TestCase):
    def test_item_command_preserves_legacy_serialization(self):
        request_id = "353fedcd-f42c-47a6-bbf4-8e9e630d89f6"
        command = Command(requestId=request_id, expectedVersion=7)
        original_request = (
            "shop:card:buy_card:353fedcd-f42c-47a6-bbf4-8e9e630d89f6:"
            '{"expectedVersion":7,"requestId":"353fedcd-f42c-47a6-bbf4-8e9e630d89f6"}'
        )
        expected = sha256(original_request.encode()).hexdigest()
        self.assertEqual(command_digest(command, "buy_card", request_id, "shop", "card"), expected)
        self.assertNotEqual(command_digest(command, "buy_card", request_id, "other", "card"), expected)

    def test_legacy_battle_omits_default_action_fields(self):
        from app.application.encounters import command_digest as battle_digest
        from app.battle_commands import Battle

        request_id = "353fedcd-f42c-47a6-bbf4-8e9e630d89f6"
        command = Battle(
            requestId=request_id, expectedVersion=3, action=dict(type="GUARD", battleId=request_id, turnId=1)
        )
        original = (
            'battle:{"requestId":"353fedcd-f42c-47a6-bbf4-8e9e630d89f6","expectedVersion":3,'
            '"action":{"type":"GUARD","battleId":"353fedcd-f42c-47a6-bbf4-8e9e630d89f6",'
            '"turnId":1,"targetId":null,"position":null}}'
        )
        expected = sha256(original.encode()).hexdigest()
        self.assertEqual(battle_digest(command, "battle"), expected)
        command.action.endTurn = False
        self.assertNotEqual(battle_digest(command, "battle"), expected)
