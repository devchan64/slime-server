from unittest import TestCase

from app.domain import world_channels as channels


class ChannelIsolation(TestCase):
    def setUp(self):
        self.series = dict(serviceStatus="OPEN", worldId="sample", worldSeasonId="s1")
        self.data = dict(openWorldOnly=True, playMode="WORLD_STORY", **channels.scope(self.series))
        self.worlds = {"field": dict(mapDefinitionId="field", monsters=[dict(hp=5)], messages=[])}

    def test_preparing_does_not_create_channels(self):
        self.series["serviceStatus"] = "PREPARING"
        self.assertIs(channels.initial_channels(self.worlds, self.series), self.worlds)

    def test_map_is_shared_but_battle_and_chat_state_are_isolated(self):
        result = channels.initial_channels(self.worlds, self.series)
        key = channels.channel_for(self.data, "field")
        self.assertEqual(result[key]["mapDefinitionId"], "field")
        result[key]["monsters"][0]["hp"] = 1
        result[key]["messages"].append("sample")
        self.assertEqual(result["field"]["monsters"][0]["hp"], 5)
        self.assertEqual(result["field"]["messages"], [])

    def test_rejects_other_world_season_and_story(self):
        key = channels.channel_for(self.data, "field")
        self.assertTrue(channels.accepts(self.data, key))
        self.assertFalse(channels.accepts({}, key))
        self.assertFalse(channels.accepts(self.data, "field"))
        self.assertFalse(channels.accepts(dict(self.data, worldSeasonId="s2"), key))
        self.assertFalse(channels.accepts(dict(self.data, worldId="other"), key))
        self.assertFalse(channels.accepts(dict(openWorldOnly=True), key))
        self.assertTrue(channels.accepts({}, "field"))

    def test_delimiter_cannot_change_scope(self):
        with self.assertRaises(ValueError):
            channels.scope(dict(self.series, worldId="sample:s1"))
