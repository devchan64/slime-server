from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app.postgres_game_events.event_actions import timed_event_action
from app.postgres_game_events import timed_event_progress as progress
from app.postgres_game_events.timed_event_records import project_timed_event_status


class TimedEventActionTests(TestCase):
    def test_projected_actions_preserve_terminal_states(self):
        self.assertEqual(timed_event_action("AVAILABLE", False), "accept")
        self.assertEqual(timed_event_action("ACCEPTED", True), "complete")
        for status in ("COMPLETED", "EXPIRED"):
            self.assertIsNone(timed_event_action(status, True))

    def test_deadline_and_completed_priority(self):
        record = SimpleNamespace(completedAt=None, deliveryDeadline=10)
        self.assertEqual(project_timed_event_status(record, 9), 'ACCEPTED')
        self.assertEqual(project_timed_event_status(record, 10), 'EXPIRED')
        record.completedAt = 9
        self.assertEqual(project_timed_event_status(record, 10), 'COMPLETED')

    def test_invalid_action_or_npc_does_not_mutate_player(self):
        definition = SimpleNamespace(giverNpcId='giver', receiverNpcId='receiver')
        offer = SimpleNamespace(definitionSnapshot=definition)
        player = {}
        with patch.object(progress, 'read_timed_event_records', return_value=({'offer': offer}, {})):
            for action, npc, reason in (
                ('other', 'giver', '지원하는 기간'),
                ('accept', 'receiver', '지정된'),
                ('complete', 'giver', '지정된'),
                ('complete', 'receiver', '먼저 의뢰'),
            ):
                with self.subTest(action=action, npc=npc), self.assertRaisesRegex(ValueError, reason):
                    progress.process_timed_event_action(player, 'player', 'offer', npc, action, 100)
                self.assertEqual(player, {})
