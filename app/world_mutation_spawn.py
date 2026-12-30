"""월드 배치에서 생성된 개체의 종·전투 편성으로 변이 후보를 고정한다."""
from secrets import randbelow

from slime_engine.units import MEDIUM, SIZE_RANK, resolve_size
from app.domain import encounter_arenas, world_channels, world_mutations
from app.domain.battle_footprint import ID, SIZE
from app.domain.battle_stats import (
    ATTACK_PERCENT, ATTACK_VALUE, BASIC_ATTACK_AVAILABLE, BODY, HP, SUPPORT_LEVEL, hit_damage, monster_attack,
)
from app.domain.field_encounter import FIELD_SLOTS, INSTANCE_ID
from app.field_monster_view import ENCOUNTER, FIELD_SPECIES, SPECIES_ID

ROLLED_INSTANCE = "mutationInstanceId"
VARIANT = "skillVariantId"


def assign(world, field, monster):
    """새 생성 식별자를 받은 시점에만 호출한다. 일반으로 뽑혀도 이전 특성은 제거한다."""
    if world_channels.WORLD not in world:
        return
    instance = monster[INSTANCE_ID]
    if monster.get(ROLLED_INSTANCE) == instance:
        return
    monster.pop(world_mutations.TRAIT, None)
    if field[encounter_arenas.FIELD_NAME] == encounter_arenas.MEADOW and monster[ID] == encounter_arenas.GUARDIAN:
        return
    encounter = field[FIELD_SLOTS][monster[ID]][ENCOUNTER]
    species = encounter[SPECIES_ID]
    stats = field[FIELD_SPECIES][species]
    roll = randbelow(100)
    can_absorb = False
    if roll >= 97:
        from app.postgres_game_monsters import equip_monster
        unit = dict(hp=stats[HP], attack=monster_attack(stats[BODY], stats[SUPPORT_LEVEL], stats[ATTACK_PERCENT]))
        equip_monster(unit, species, encounter.get(VARIANT))
        can_absorb = (unit.get(BASIC_ATTACK_AVAILABLE, True) and unit[HP] >= 10
                      and hit_damage(unit[ATTACK_VALUE], 0, False) >= 4)
    size = resolve_size(encounter.get(SIZE), species)
    trait = world_mutations.choose(roll, movable=3 + SIZE_RANK[MEDIUM] > SIZE_RANK[size], can_absorb=can_absorb)
    if trait:
        monster[world_mutations.TRAIT] = trait
    monster[ROLLED_INSTANCE] = instance
    world_mutations.count_spawn(world, monster)
