from unittest import TestCase
from unittest.mock import patch

from app.application import costumes


class WorldQualificationTests(TestCase):
    def setUp(self):
        self.series = dict(serviceStatus="PREPARING", seasons=dict(initial=dict(
            storyId="sample", number=1, sceneCount=2,
            episodes=[dict(id="first", end=1, ko="처음", en="First"),
                      dict(id="last", end=2, ko="끝", en="Last")])))
        self.data = dict(achievementSeasonId="initial", garamPlayback=dict(
            completedScenes=["sample-SC0001", "sample-SC0002"]))
        self.player = dict(id="sample", data=self.data)

    def view(self):
        with patch.object(costumes, "policy", return_value=(self.series, {})):
            return costumes.world_qualification(self.player)

    def test_preparing_keeps_qualification_without_entry(self):
        status = self.view()
        self.assertTrue(status["qualified"])
        self.assertFalse(status["unlocked"])
        self.series["serviceStatus"] = "OPEN"
        self.assertTrue(self.view()["unlocked"])

    def test_duplicate_ending_does_not_replace_missing_scene(self):
        self.series["serviceStatus"] = "OPEN"
        self.data["garamPlayback"]["completedScenes"] = ["sample-SC0002"] * 2
        status = self.view()
        self.assertFalse(status["qualified"])
        self.assertFalse(status["unlocked"])
        self.assertEqual(status["progress"]["percent"], 50)
        self.assertEqual([row["id"] for row in status["remaining"]], ["first"])

    def test_review_and_unregistered_profiles_cannot_unlock(self):
        self.series["serviceStatus"] = "OPEN"
        self.data["developerStoryCheckpoint"] = True
        self.assertFalse(self.view()["unlocked"])
        self.data.pop("developerStoryCheckpoint")
        self.data["achievementSeasonId"] = "unknown"
        self.assertFalse(self.view()["unlocked"])
