from unittest import TestCase

from app.story_engine.pictures import reading_turn, referenced_pictures


class TextOnlyTests(TestCase):
    def test_text_only_does_not_request_an_asset_or_portrait(self):
        line = dict(actor="안내인", text="잠깐.", picture="text-only")
        self.assertEqual(reading_turn(line, {}, self.fail, self.fail),
                         dict(speaker="안내인", line="잠깐.", textOnly=True))

    def test_picture_omission_and_explicit_return(self):
        line = dict(actor="안내인", text="여기예요.")
        pictures = {"door": dict(asset="door-main", alt="문")}
        turn = reading_turn(line, pictures, str, str)
        self.assertNotIn("textOnly", turn)
        self.assertNotIn("propImage", turn)
        self.assertEqual(reading_turn(dict(line, picture="door"), pictures, str, str)["propImage"]["url"], "door-main")

    def test_directives_are_not_assets_and_unknown_ids_still_require_a_picture(self):
        bindings = dict(illustrations=dict(screens=dict(start="text-only", join="hold", next="door")),
                        narration=dict(next=[dict(picture="text-only"), dict(picture="unknown")]))
        self.assertEqual(referenced_pictures(bindings), {"door", "unknown"})
