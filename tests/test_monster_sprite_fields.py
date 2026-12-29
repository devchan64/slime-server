"""필드와 전투에서 개체별 시트를 찾는 공개 식별자를 검증한다."""
from unittest import TestCase

from app.field_monster_view import monster_sprite_fields, project_field_monster


class MonsterSpriteTests(TestCase):
    def test_existing_field_slots_recover_species_and_size(self):
        species_sizes = {
            "field-rabbit": "small",
            "reed-crawler": "small",
            "lantern-moth": "small",
            "crystal-bat": "small",
            "ash-fox": "medium",
            "stone-ear-vole": "small",
            "reed-weasel": "medium",
            "chestnut-knight": "small",
            "lotus-duck": "small",
            "amber-mole": "medium",
            "coal-panda": "medium",
            "salt-penguin": "small",
            "cactus-golem": "medium",
            "crescent-owl": "small",
            "cloud-ram": "medium",
            "jade-beetle": "small",
            "turnip-sprout": "small",
        }
        for species, size in species_sizes.items():
            with self.subTest(species=species):
                encounter = dict(speciesId=species, sizeClass=size)
                field = dict(slots={"slot": dict(encounter=encounter)},
                             species={species: dict(name=species, englishName=species)})
                slot = dict(id="slot", state="AVAILABLE")
                symbol = project_field_monster(slot, field)
                self.assertEqual(symbol["sizeClass"], size)
                self.assertEqual(symbol["monsterTypeId"], species)
                self.assertEqual(symbol["nameTranslations"]["ko"], species)
                self.assertEqual(monster_sprite_fields(species),
                                 dict(appearance="beast", monsterTypeId=species))
                self.assertNotIn("monsterTypeId", slot)
