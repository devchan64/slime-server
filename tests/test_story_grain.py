import json
import unittest
from app import story_grain as g
from app.postgres_game_world import load_worlds
from app.rule_errors import RuleError


class GrainTransportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fields = {}
        load_worlds(cls.fields)

    def setUp(self):
        self.data = {g.PLAYBACK: {g.COMPLETED: [g.HANDOVER]}}

    def act(self, step, now, scene=g.RECEIPT):
        return g.confirm_transport(self.data, scene, step, self.fields, now)

    def test_arrival_and_reconnect(self):
        self.act(g.NOTE, 10, g.HANDOVER)
        self.act(g.END, 12, g.HANDOVER)
        cart = self.data[g.PLAYBACK][g.CART]
        self.assertEqual(cart[g.DEPARTURE], 10)
        self.assertEqual(cart[g.ROUTE][0], ['mill-ridge', 18, 9])
        self.assertEqual(cart[g.ROUTE][-1], ['granary-flats', 16, 12])
        due = 10 + (len(cart[g.ROUTE])-1)/1.5
        with self.assertRaises(RuleError):
            self.act(g.CARGO, due)
        self.act(g.ARRIVE, 13)
        self.data = json.loads(json.dumps(self.data))
        for step in (g.CARGO, g.SHARE):
            with self.assertRaises(RuleError):
                self.act(step, due-0.01)
        self.assertTrue(self.act(g.CARGO, due))
        self.assertTrue(self.act(g.SHARE, due+1))

    def test_legacy(self):
        self.assertFalse(self.act(g.CARGO, 30))
        with self.assertRaises(RuleError):
            self.act(g.CARGO, 30)
        self.assertTrue(self.act(g.CARGO, 1000))

    def test_no_handover(self):
        self.data[g.PLAYBACK].clear()
        with self.assertRaises(RuleError):
            self.act(g.ARRIVE, 1)

    def test_disconnected(self):
        self.fields = {**self.fields, g.TOWN: None}
        with self.assertRaises(RuleError):
            self.act(g.NOTE, 1, g.HANDOVER)
        self.assertNotIn(g.CART, self.data[g.PLAYBACK])
