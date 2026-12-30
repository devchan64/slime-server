from copy import deepcopy
from unittest import TestCase

from app.application import world_navigation as navigation
from app.rule_errors import RuleError


class WorldNavigationTests(TestCase):
    def setUp(self):
        self.data = dict(openWorldOnly=True, playMode="WORLD_STORY", worldId="sample",
                         worldSeasonId="first", position=dict(column=1, row=1), fp=0)

    def test_single_destination_restores_without_movement(self):
        original = deepcopy(self.data)
        navigation.replace(self.data, "a", 0)
        result = navigation.replace(self.data, "b", 1)
        self.assertEqual(navigation.current(deepcopy(self.data)), dict(mapId="b", revision=2))
        self.assertEqual(navigation.replace(self.data, "b", 2), result)
        self.assertEqual(navigation.replace(self.data, None, 2), dict(mapId=None, revision=3))
        self.data.pop("worldDestination")
        self.assertEqual(self.data, original)

    def test_delayed_arrival_and_stale_change_keep_new_revision(self):
        old = navigation.replace(self.data, "a", 0)
        navigation.replace(self.data, "b", 1)
        latest = navigation.replace(self.data, "a", 2)
        navigation.arrive(self.data, "a", old)
        with self.assertRaises(RuleError):
            navigation.replace(self.data, None, 1)
        self.assertEqual(navigation.current(self.data), latest)
        navigation.arrive(self.data, "a", latest)
        self.assertEqual(navigation.current(self.data), dict(mapId=None, revision=4))

    def test_season_and_story_do_not_reuse_guidance(self):
        navigation.replace(self.data, "a", 0)
        self.data["worldSeasonId"] = "second"
        self.assertEqual(navigation.current(self.data), dict(mapId=None, revision=0))
        self.data["openWorldOnly"] = False
        self.assertIsNone(navigation.current(self.data))
        with self.assertRaises(RuleError):
            navigation.replace(self.data, "b", 0)
