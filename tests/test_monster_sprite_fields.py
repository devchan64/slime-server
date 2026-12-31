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

    def test_field_only_sprites_do_not_publish_private_encounter_data(self):
        for species in ('stone-crab', 'ridge-boar', 'crystal-lizard', 'moss-turtle', 'mist-frog',
                        'ember-hedgehog', 'sand-scorpion', 'beast', 'giant'):
            with self.subTest(species=species):
                size = 'large' if species == 'giant' else 'small'
                field = dict(slots={'a': dict(encounter=dict(speciesId=species, sizeClass=size, enemyCount=3))},
                             species={species: dict(name='시험', englishName='Sample', defense=5)})
                saved = dict(id='a', state='AVAILABLE', monsterInstanceId='internal', enemyCount=3,
                             encounterId='private', drops=['item'], riskGrade='HIGH')
                result = project_field_monster(saved, field)
                self.assertEqual(result, dict(id='a', state='AVAILABLE', monsterTypeId=species,
                    appearance='giant' if species == 'giant' else 'beast', sizeClass=size,
                    name='시험', nameTranslations=dict(ko='시험', en='Sample')))
                self.assertEqual(project_field_monster(result, field), result)
                self.assertNotIn('name', saved)
                self.assertEqual(monster_sprite_fields(species), {})

    def test_legacy_base_sprite_and_incomplete_slots_stay_unchanged(self):
        for species in ('slime', 'unknown', 'stone-crab'):
            field = dict(slots={'a': dict(encounter=dict(speciesId=species, sizeClass='small'))},
                         species={species:dict(name='시험', englishName='Sample')})
            saved = dict(id='a', state='AVAILABLE')
            for original in (dict(saved, appearance='giant'), dict(saved, monsterTypeId='field-rabbit')):
                self.assertEqual(project_field_monster(original, field), original)
            if species != 'stone-crab':
                self.assertEqual(project_field_monster(saved, field), saved)
            del field['species'][species]['englishName']
            self.assertEqual(project_field_monster(saved, field), saved)
            del field['species']
            self.assertEqual(project_field_monster(saved, field), saved)
            self.assertEqual(project_field_monster(saved), saved)
