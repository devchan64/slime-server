from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from app import postgres_game_entry as entry


class StoryVisitMapTests(TestCase):
    def test_only_garam_destinations_survive_in_both_world_formats(self):
        scenes = {"one": {"bindings": {
            "regions": {"entry": {"position": {"mapId": "start"}}},
            "positions": {"finish": {"mapId": "finish"}},
            "encounters": {"fight": {"mapId": "rock"}},
            "stage": {"mapId": "backdrop"},
        }}}
        fields = {}
        for key in ("start", "finish", "rock", "backdrop", "unused", "waterknot"):
            fields[key] = {f"worldV{v}": {"id": key, "connections": [
                {"target": other} for other in ("unused", "finish") if other != key
            ]} for v in (1, 2)}
        original = deepcopy(fields)
        with patch.object(entry, "garam_release", return_value=({"scenes": scenes}, {})):
            for version in (1, 2):
                for player in ({}, {"characterStoryId": "garam"}, {"openWorldOnly": True}):
                    nodes = entry.world_map_nodes(player, fields, version)
                    self.assertEqual([node["id"] for node in nodes], ["start", "finish", "rock"])
                    self.assertEqual(nodes[0]["connections"], [{"target": "finish"}])
                world = dict(openWorldOnly=True, playMode="WORLD_STORY")
                self.assertEqual(len(entry.world_map_nodes(world, fields, version)), 6)
                trace = entry.world_map_nodes({"characterStoryId": "trace"}, fields, version)
                self.assertEqual([node["id"] for node in trace], ["waterknot"])
        self.assertEqual(fields, original)

    def test_transit_maps_connect_visits_without_exposing_side_routes(self):
        positions = {"origin": {"mapId": "start"}, "end": {"mapId": "finish"}}
        document = {"scenes": {"one": {"bindings": {"positions": positions}}}}
        links = {"start": ["road"], "road": ["pass", "unused"], "pass": ["finish"],
                 "finish": [], "unused": []}
        fields = {key: {f"worldV{v}": {"id": key, "connections": [{"target": t} for t in targets]}
                        for v in (1, 2)} for key, targets in links.items()}
        with patch.object(entry, "garam_release", return_value=(document, {})), \
             patch.object(entry, "GARAM_TRANSIT_MAPS", {("start", "finish"): ("road", "pass")}):
            for version in (1, 2):
                nodes = entry.world_map_nodes({}, fields, version)
                self.assertEqual([n["id"] for n in nodes], ["start", "road", "pass", "finish"])
                self.assertEqual([n["connections"] for n in nodes],
                                 [[{"target": "road"}], [{"target": "pass"}], [{"target": "finish"}], []])
            del positions["end"]
            self.assertEqual(entry.garam_visit_maps(), {"start"})
