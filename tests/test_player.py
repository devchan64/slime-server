"""상태만 갱신하는 정산과 채널 전환 명령의 차이."""

from unittest import TestCase

from app.domain.player import advance_player, advance_version, enter_channel


class PlayerTests(TestCase):
    def test_settlement_and_channel_transfer(self):
        player = dict(data=dict(version=4), head=7, channel="a", epoch=1)
        advance_version(player["data"])
        self.assertEqual(player["head"], 7)
        advance_player(player)
        self.assertEqual((player["data"]["version"], player["head"]), (6, 8))
        enter_channel(player, "b")
        advance_player(player)
        self.assertEqual(player, dict(data=dict(version=7), head=1, channel="b", epoch=2))

    def test_missing_version_does_not_advance_cursor(self):
        player = dict(data={}, head=7)
        with self.assertRaises(KeyError):
            advance_player(player)
        self.assertEqual(player["head"], 7)
