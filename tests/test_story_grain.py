import json
import unittest
from app import story_grain as g
from app.postgres_game_world import load_worlds
from app.rule_errors import RuleError
from app.story_release import load_release


class GrainTransportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fields = {}
        load_worlds(cls.fields)

    def setUp(self):
        self.data = {g.PLAYBACK: {g.COMPLETED: [g.HANDOVER]}}

    def act(self, step, now, scene=g.RECEIPT):
        return g.confirm_transport(self.data, scene, step, self.fields, now)

    def test_rescue_handoff_and_interview_require_city_entry(self):
        # 곡창들에서 인계를 끝내면 도시 입장 절차를 지나지 않고 면담까지 진행된다.
        scenes = load_release()[0]["scenes"]
        approach = self.fields[g.DESTINATION]
        town = self.fields[g.TOWN]
        gate = next(entry for entry in approach[g.CONNECTIONS] if entry[g.TARGET] == g.TOWN)
        start = g.point(g.waypoint_arrival(approach[g.VIEW], gate, town[g.VIEW]))
        for scene, actions in (
            ("CS-GARAM-SC0121", ("route", "handoff")),
            ("CS-GARAM-SC0122", ("compare", "record")),
            ("CS-GARAM-SC0123", ("goods", "check")),
        ):
            bindings = scenes[scene]["bindings"]
            position = bindings["regions"]["entry"]["position"]
            self.assertEqual(position["mapId"], "grainstead")
            for action in actions:
                self.assertEqual(bindings["positions"][action], position)
            end = g.point(position)
            self.assertGreater(len(g.path(town, start, end)), 1)
            start = end

    def test_distribution_meeting_round_trip(self):
        # 인계터에서 도시 배분소로 들어간 뒤 다시 외부 곡창 조사 지점에 닿아야 한다.
        scenes = load_release()[0]["scenes"]
        meeting = scenes["CS-GARAM-SC0126"]["bindings"]
        desk = scenes["CS-GARAM-SC0123"]["bindings"]["positions"]["goods"]
        self.assertEqual(meeting["regions"]["entry"]["position"], desk)
        self.assertEqual(meeting["positions"]["depart"], desk)
        start = scenes["CS-GARAM-SC0125"]["bindings"]["positions"]["handoff"]
        end = scenes["CS-GARAM-SC0127"]["bindings"]["positions"]["stand"]
        for source, target in ((start, desk), (desk, end)):
            field = self.fields[source["mapId"]]
            destination = self.fields[target["mapId"]]
            gate = next(entry for entry in field[g.CONNECTIONS] if entry[g.TARGET] == target["mapId"])
            arrival = g.waypoint_arrival(field[g.VIEW], gate, destination[g.VIEW])
            self.assertTrue(g.path(field, g.point(source), g.point(gate)))
            self.assertTrue(g.path(destination, g.point(arrival), g.point(target)))

    def test_buyer_meeting_requires_city_and_loading_site(self):
        scenes = load_release()[0]["scenes"]
        meeting = scenes["CS-GARAM-SC0133"]["bindings"]
        room = meeting["regions"]["entry"]["position"]
        cart = meeting["positions"]["note"]
        self.assertEqual(room, scenes["CS-GARAM-SC0154"]["bindings"]["regions"]["entry"]["position"])
        self.assertEqual(cart, scenes["CS-GARAM-SC0123"]["bindings"]["positions"]["goods"])
        field, town = self.fields[g.DESTINATION], self.fields[g.TOWN]
        gate = next(entry for entry in field[g.CONNECTIONS] if entry[g.TARGET] == g.TOWN)
        start = scenes["CS-GARAM-SC0132"]["bindings"]["positions"]["confirm"]
        self.assertTrue(g.path(field, g.point(start), g.point(gate)))
        arrival = g.waypoint_arrival(field[g.VIEW], gate, town[g.VIEW])
        following = scenes["CS-GARAM-SC0134"]["bindings"]
        route = [arrival, room, cart, following["regions"]["entry"]["position"], following["positions"]["route"]]
        for origin, target in zip(route, route[1:]):
            self.assertEqual(target["mapId"], g.TOWN)
            self.assertGreater(len(g.path(town, g.point(origin), g.point(target))), 1)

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
