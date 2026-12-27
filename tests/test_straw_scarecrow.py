"""곡창들 심볼의 공개 외형과 전투 시트 식별자를 검증한다."""
from unittest import TestCase

from app.field_monster_view import monster_sprite_fields, project_field_monster


class StrawScarecrowTests(TestCase):
    def test_field_and_battle_use_same_sheet_and_keep_legacy_appearance(self):
        species = "straw-scarecrow"
        symbol = dict(id="slot", state="AVAILABLE", encounterId="private")
        field = dict(slots=dict(slot=dict(encounter=dict(speciesId=species, sizeClass="small"))),
                     species={species: dict(name="밀짚허수아비", englishName="Straw Scarecrow")})
        visible = project_field_monster(symbol, field)
        self.assertEqual(visible["nameTranslations"], dict(ko="밀짚허수아비", en="Straw Scarecrow"))
        self.assertEqual(visible["sizeClass"], "small")
        self.assertNotIn("encounterId", visible)
        self.assertEqual(monster_sprite_fields(species), dict(appearance="beast", monsterTypeId=species))
        self.assertEqual((visible["appearance"], visible["monsterTypeId"]), ("beast", species))
        self.assertNotIn("monsterTypeId", symbol)
