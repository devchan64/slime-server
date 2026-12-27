"""재접속 시 중간 이벤트 하나라도 복구할 수 없으면 최신 상태만 보낸다."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import MagicMock, patch

from app.application import stream


class StreamReplayTests(TestCase):
    def setUp(self):
        self.mark = dict(generation=2, epoch=3, cursor=2)
        self.current = dict(**self.mark, version=5, members=[], spectating=None, storyBattles=[],
                            spectatorChatRevision=0, me=dict(id=1), channel=dict(id=4), serverTime=100)
        self.rows = [dict(seq=i, payload=dict(deepcopy(self.current), stream="field-1", cursor=i,
                                              serverTime=80+i)) for i in (1, 2)]
        connection = MagicMock()
        connection.execute.return_value.fetchall.return_value = self.rows
        self.connect = MagicMock()
        self.connect.return_value.__enter__.return_value = connection
        self.connection = connection

    def deliver(self, cursor=0, version=None):
        with patch.multiple(stream, connect=self.connect, live_session=MagicMock(),
                            selected_roster=MagicMock(return_value=(None, dict(id=1), None)),
                            refresh_connection=MagicMock(), snapshot=MagicMock(return_value=self.current)):
            return stream.delivery(dict(player=1, generation=2), dict(self.mark, cursor=cursor), version)

    def test_complete_replay_preserves_stored_events_and_resumes_once(self):
        original = deepcopy(self.rows)
        frames, mark, revision = self.deliver()
        self.assertEqual([frame["type"] for frame in frames], ["resumed", "state", "state"])
        self.assertEqual(mark, self.mark)
        self.assertNotIn("stream", frames[-1]["state"])
        self.assertEqual(self.rows, original)
        self.assertEqual(self.current["serverTime"], 100)
        self.assertEqual(self.deliver(cursor=2, version=revision)[0], [])

    def test_old_or_incomplete_intermediate_event_discards_entire_replay(self):
        original = deepcopy(self.rows[0]["payload"])
        for change in (dict(stream="legacy"), dict(epoch=7), dict(cursor=2), dict(me=None),
                       dict(battle={}), dict(battle=dict(field={}, log=[], tactics={}, order=[], index=0, units=[None]))):
            with self.subTest(change=change):
                self.rows[0]["payload"] = dict(original, **change)
                self.assertEqual(self.deliver()[0], [dict(type="snapshot", state=self.current)])

    def test_large_gap_skips_query(self):
        self.current["cursor"] = 33
        self.assertEqual(self.deliver()[0], [dict(type="snapshot", state=self.current)])
        self.connection.execute.assert_not_called()

    def test_older_result_for_same_battle_prevents_partial_replay(self):
        latest = dict(battleId="sample", coins=2)
        self.current["lastResult"] = latest
        self.current["me"]["lastResult"] = latest
        self.rows[-1]["payload"] = dict(self.current, stream="field-1")
        self.rows[0]["payload"]["lastResult"] = dict(latest, coins=1)
        self.assertEqual(self.deliver()[0], [dict(type="snapshot", state=self.current)])

    def test_story_opponent_needs_human_appearance_and_size(self):
        battle = dict(field={}, log=[], tactics={}, order=[], index=0)
        opponent = dict(storyOpponent=True, appearance="human", sizeClass="medium")
        self.assertTrue(stream.can_replay_battle(dict(battle, units=[opponent])))
        self.assertFalse(stream.can_replay_battle(dict(battle, units=[dict(opponent, sizeClass=None)])))
        self.assertFalse(stream.can_replay_battle(dict(battle, units=[dict(opponent, appearance="old")])))
