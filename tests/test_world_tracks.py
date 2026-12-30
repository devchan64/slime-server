from unittest import TestCase
from unittest.mock import patch

from app import world_tracks as tracks
from app.field_monster_view import project_field_monster


def pos(x, y):
    return dict(column=x, row=y)


class TrackTests(TestCase):
    def setUp(self):
        self.unit = dict(id="m", monsterInstanceId="a", position=pos(2, 2), state="AVAILABLE")
        self.world = dict(worldSeasonId="first", worldSeasonEndsAt=900, monsters=[self.unit])
        self.field = dict(slots={"m": dict(encounter=dict(speciesId="field-rabbit"))},
                          terrain=dict(columns=6, rows=6), edges=set(), sizes={},
                          cells={(x,y) for x in range(6) for y in range(6)},
                          spawn=dict(startPoint=pos(0,0), safeRadius=0))

    def test_fixed_refresh_expiry_and_new_instance(self):
        self.assertTrue(tracks.advance(self.world, self.field, 0))
        trace, = tracks.active_traces(self.unit, 0)
        self.assertEqual(trace["position"], pos(2, 1))
        self.assertNotIn("worldTracks", project_field_monster(self.unit))
        self.assertFalse(tracks.advance(self.world, self.field, 179))
        self.assertEqual(tracks.active_traces(self.unit, 180), [])
        self.assertTrue(tracks.advance(self.world, self.field, 180))
        self.assertEqual(tracks.active_traces(self.unit, 180)[0]["sequence"], 2)
        self.unit["state"] = "COOLDOWN"
        self.assertEqual(tracks.active_traces(self.unit, 181), [])
        self.unit.update(state="AVAILABLE", monsterInstanceId="b")
        self.assertEqual(tracks.active_traces(self.unit, 182), [])
        tracks.advance(self.world, self.field, 880)
        current, = tracks.active_traces(self.unit, 880)
        self.assertEqual((current["sequence"], current["expiresAt"]), (1, 900))
        self.assertEqual(tracks.active_traces(self.unit, 900), [])

    def test_connected_second_ring_only(self):
        self.field["spawn"] = dict(startPoint=pos(2,2), safeRadius=1)
        self.field["edges"].add(frozenset(((2,1),(2,0))))
        self.assertEqual(tracks.habitat_cell(self.field, pos(2,2)), pos(1,1))
        self.field["cells"] = {(2,2), (2,1), (2,0)}
        self.assertIsNone(tracks.habitat_cell(self.field, pos(2,2)))

    def test_roam_leaves_the_departure_cell_only_after_a_real_step(self):
        self.field["sizes"]["m"] = "small"
        self.unit.update(movement=dict(mode="ROAM", interval=12, turn=0, radius=2,
                                       origin=pos(2,2), nextAt=0))
        tracks.advance(self.world, self.field, 1)
        self.assertEqual(tracks.active_traces(self.unit, 1), [])
        tracks.advance(self.world, self.field, 20)
        trace, = tracks.active_traces(self.unit, 20)
        self.assertEqual(trace["position"], pos(2,2))
        self.assertEqual(trace["traceKind"], "grass")
        self.assertEqual(self.unit["position"], pos(2,1))
        self.field["cells"] = {(2,1)}
        tracks.advance(self.world, self.field, 40)
        self.assertEqual(tracks.active_traces(self.unit, 40), [trace])

    def test_moving_retention_and_snapshot(self):
        self.assertEqual([tracks.retention(i) for i in (1,10,12,90)], [24,12,10,3])
        self.unit.update(movement=dict(mode="ROAM", interval=12))
        tracks.advance(self.world, self.field, 0)
        self.assertEqual(tracks.active_traces(self.unit, 0), [])
        for index in range(11):
            old = self.unit["position"]
            other = dict(self.unit, id="peer", monsterInstanceId="b", position=pos(2,5))
            self.world["monsters"] = [self.unit, other]
            self.field["slots"]["peer"] = self.field["slots"]["m"]
            self.unit["position"] = pos(3-index%2,2)
            tracks.refresh(self.world, self.field, self.unit, old, index*12)
        self.world["monsters"].pop()
        traces = tracks.active_traces(self.unit, 120)
        self.assertEqual([t["sequence"] for t in traces], list(range(2,12)))
        self.assertEqual([t["groupMinimum"] for t in traces[:2]], [1,2])

    def test_story_and_safe_departures(self):
        with patch.object(tracks, "roam", return_value=False):
            tracks.advance(dict(monsters=[self.unit]), self.field, 1)
        self.assertNotIn("worldTracks", self.unit)
        self.unit.update(movement=dict(mode="ROAM", interval=12))
        tracks.refresh(self.world, self.field, self.unit, pos(0,0), 2)
        self.assertEqual(tracks.active_traces(self.unit, 2), [])

    def test_private_discounts_expire_and_follow_only_one_trace(self):
        from app.application.tracking import offers
        from app.domain import world_season

        start = 313200
        self.world.update(worldSeasonEndsAt=start+world_season.DURATION, mapDefinitionId="lake")
        data = dict(worldId="sample", worldSeasonId="first", worldSeasonStartsAt=start,
                    worldSeasonPolicyVersion=1, mode="FIELD", position=pos(2,2))
        tracks.advance(self.world, self.field, start)
        first, = offers(data, self.world, start)
        self.assertEqual((first["freshUntil"], first["clearUntil"]), (start+30, start+90))
        reader = dict(data, worldTrackReads={first["trackId"]: dict(paid=2, expiresAt=start+180)})
        self.assertEqual(next(offers(reader, self.world, start))["preciseCost"], 2)
        self.assertEqual(next(offers(data, self.world, start))["preciseCost"], 4)
        self.assertEqual(list(offers(dict(data, mode="BATTLE"), self.world, start)), [])
        self.assertEqual(list(offers(dict(data, position=pos(5,5)), self.world, start)), [])
        tracks.advance(self.world, self.field, start+180)
        second, = offers(reader, self.world, start+180)
        self.assertNotEqual(first["trackId"], second["trackId"])
        self.assertEqual(second["preciseCost"], 4)
