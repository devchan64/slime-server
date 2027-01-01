"""정찰 전 필드 심볼의 공개 필드만 복사한다. 내부 배치·전투 기록은 제외한다."""
from app.domain.spawn_policy import RISK
from app.domain import game_states, world_mutations
from copy import deepcopy

from app.domain import habitat_skills, monster_species, spore_snail
from app.domain.battle_footprint import APPEARANCE, GIANT, ID, SIZE

FIELD_SLOTS = "slots"
FIELD_SPECIES = "species"
ENCOUNTER = "encounter"
SPECIES_ID = "speciesId"
MONSTER_TYPE_ID = "monsterTypeId"
NAME = "name"
ENGLISH_NAME = "englishName"
# 개체별 시트가 없는 클라이언트에서도 기본 외형으로 표시한다.
BEAST = "beast"
STRAW_SCARECROW = "straw-scarecrow"
APPLE_MIMIC = "apple-mimic"
MONSTER_BASE_APPEARANCE = {
    monster_species.FIELD_RABBIT: BEAST,
    monster_species.REED_CRAWLER: BEAST,
    monster_species.LANTERN_MOTH: BEAST,
    "crystal-bat": BEAST,
    monster_species.ASH_FOX: BEAST,
    habitat_skills.ROCK_MOUSE: BEAST,
    habitat_skills.MARSH_WEASEL: BEAST,
    spore_snail.SPECIES: BEAST,
    STRAW_SCARECROW: BEAST,
    APPLE_MIMIC: BEAST,
    "chestnut-knight": BEAST,
    "lotus-duck": BEAST,
    "amber-mole": BEAST,
    "coal-panda": BEAST,
    "salt-penguin": BEAST,
    "cactus-golem": BEAST,
    "crescent-owl": BEAST,
    "cloud-ram": BEAST,
    "jade-beetle": BEAST,
    "turnip-sprout": BEAST,
}


def monster_sprite_fields(species: str | None) -> dict:
    if species not in MONSTER_BASE_APPEARANCE:
        return {}
    return {APPEARANCE: MONSTER_BASE_APPEARANCE[species], MONSTER_TYPE_ID: species}


# 필드 심볼만 보완한다. 전투·관전의 기존 외형 계약은 유지한다.
FIELD_BASE_APPEARANCE = {
    GIANT: GIANT,
    BEAST: BEAST,
    "ridge-boar": BEAST,
    "stone-crab": BEAST,
    "crystal-lizard": BEAST,
    "moss-turtle": BEAST,
    "ember-hedgehog": BEAST,
    "sand-scorpion": BEAST,
    "mist-frog": BEAST,
}


def field_sprite_fields(monster: dict, field: dict) -> dict:
    """저장된 필드 심볼에 외형이 없으면 해당 배치의 종과 체급을 복원한다."""
    slot = field.get(FIELD_SLOTS, {}).get(monster[ID], {})
    encounter = slot.get(ENCOUNTER, {})
    species = encounter.get(SPECIES_ID)
    fields = monster_sprite_fields(species)
    if not fields and species in FIELD_BASE_APPEARANCE:
        # 이전 저장본의 명시적 외형은 보존하고, 자료가 불완전하면 원래 응답을 유지한다.
        definition = field.get(FIELD_SPECIES, {}).get(species)
        if APPEARANCE in monster or not definition or not encounter.get(SIZE):
            return {}
        if not all(isinstance(definition.get(key), str) and definition[key].strip() for key in (NAME, ENGLISH_NAME)):
            return {}
        fields = {APPEARANCE: FIELD_BASE_APPEARANCE[species], MONSTER_TYPE_ID: species}
    if not fields:
        return {}
    definition = field[FIELD_SPECIES][species]
    fields.update(sizeClass=encounter[SIZE], name=definition[NAME],
                  nameTranslations=dict(ko=definition[NAME], en=definition[ENGLISH_NAME]))
    return fields


PUBLIC_FIELD_MONSTER_KEYS = frozenset({
    RISK, world_mutations.TRAIT, 'id', 'position', 'facing', 'disposition', 'state', APPEARANCE, SIZE,
    NAME, 'nameTranslations', MONSTER_TYPE_ID, 'heightRatio',
})
PUBLIC_MONSTER_MOVEMENT_KEYS = frozenset({'mode', 'interval'})


def project_field_monster(current_monster_record, field=None):
    public_monster_record = {
        current_field_name: deepcopy(current_field_value)
        for current_field_name, current_field_value in current_monster_record.items()
        if current_field_name in PUBLIC_FIELD_MONSTER_KEYS
    }
    if field and MONSTER_TYPE_ID not in public_monster_record:
        public_monster_record = field_sprite_fields(current_monster_record, field) | public_monster_record
    if 'movement' in current_monster_record:
        public_monster_record['movement'] = {
            current_field_name: deepcopy(current_field_value)
            for current_field_name, current_field_value in current_monster_record['movement'].items()
            if current_field_name in PUBLIC_MONSTER_MOVEMENT_KEYS
        }
    if current_monster_record['state'] == game_states.MONSTER_ENGAGED:
        if current_monster_record.get('spectatableBattleId'):
            public_monster_record['spectatableBattleId'] = current_monster_record['spectatableBattleId']
        public_monster_record['combatIndicator'] = dict(effect='BATTLE_ACTIVE',
            labelTranslations=dict(ko='전투 중', en='In battle'))
    return public_monster_record
