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

    def test_default_transition_preserves_existing_receipt(self):
        from hashlib import sha256
        from app import world_commands
        from app.application.travel import travel_digest
        from app.postgres_game_travel import Transition

        kind = world_commands.TRANSITION
        raw = '{"requestId":"00000000-0000-0000-0000-000000000001","expectedVersion":2,"connectionId":"exit"}'
        command = Transition.model_validate_json(raw)
        previous = sha256(f"{kind}:None:{raw}".encode()).hexdigest()
        self.assertEqual(travel_digest(kind, None, command), previous)
        alternate = command.model_copy(update=dict(destinationChannelId="ow:sample:first:town-2"))
        self.assertNotEqual(travel_digest(kind, None, alternate), previous)
