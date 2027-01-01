"""월드 수첩은 최초 증거의 기준을 유지한다. 공개 응답에는 원본 전투·요청 ID를 싣지 않는다."""
from app.domain import game_states, story_regions, world_hunt_fields as drops, world_mutations

from app.domain.battle_footprint import APPEARANCE, ID

SPECIES = "species"
NAME = "name"
ENGLISH = "englishName"
OBSERVATION = "observation"
REQUIRED = "required"
REPORTED = "reportedAt"
MUTATIONS = "mutations"
EFFECTS = "effects"
NAMES = "nameTranslations"
REGION = "mapId"
LOOT = "receivedMaterials"
SEEN = "observedActions"
MAP_VIEW = "worldV2"
ACTION_TYPES = (game_states.ACTION_ATTACK, game_states.ACTION_SKILL, game_states.ACTION_MOVE)
CORE = (OBSERVATION, drops.ENGAGEMENT, drops.KILL)
ALL = (*CORE, drops.SAMPLE)


def start(data, species, table):
    record = data.setdefault(drops.EVIDENCE, {}).setdefault(species, {})
    if REQUIRED not in record:
        # 이전 전투의 미기록 드롭 표를 원물 없는 종으로 해석하지 않는다.
        needs_sample = table is None or any(item.get(drops.CHANCE, 0) > 0 for item in table[drops.MATERIALS])
        record.update(version=1, required=list(ALL if needs_sample else CORE))
    return record


def observe(data, field, species, map_id, source_id, now, *, monster=None):
    if not story_regions.is_world_player(data):
        return
    record = start(data, species, field.get(drops.DROPS, {}).get(species))
    origin = dict(mapId=map_id, sourceId=source_id, recordedAt=now, version=1)
    record.setdefault(OBSERVATION, origin)
    definition = field.get(SPECIES, {}).get(species, {})
    if definition.get(NAME) and definition.get(ENGLISH):
        record[NAMES] = dict(ko=definition[NAME], en=definition[ENGLISH])
    if monster and monster.get(world_mutations.TRAIT):
        record.setdefault(MUTATIONS, {}).setdefault(monster[world_mutations.TRAIT], origin)


def encounter(data, battle, unit, origin):
    record = start(data, unit[APPEARANCE], battle.get(drops.DROPS))
    record.setdefault(drops.ENGAGEMENT, origin)
    if unit[ID] in battle[drops.FINISHES]:
        record.setdefault(drops.KILL, dict(origin, unitId=unit[ID]))
    for action in unit.get(SEEN, ()):
        record.setdefault(SEEN, {}).setdefault(action, origin)
    trait = unit.get(world_mutations.TRAIT)
    if trait:
        record.setdefault(MUTATIONS, {}).setdefault(trait, origin)
        if unit.get(world_mutations.TRIGGERED):
            record.setdefault(EFFECTS, {}).setdefault(trait, origin)


def complete(record):
    required = record.get(REQUIRED, ALL)
    return tuple(required) in (CORE, ALL) and all(record.get(key) for key in required)


def translated_name(definition, fallback):
    ko = definition.get(NAME) or fallback
    return dict(ko=ko, en=definition.get(ENGLISH) or ko)


def sample_materials(record):
    """이전 저장본은 최초 표본과 무손상 기록으로 증명되는 원물만 인정한다."""
    keys = {key for key, row in record.get(LOOT, {}).items() if row.get(drops.SAMPLE)}
    for kind in (drops.SAMPLE, drops.UNDAMAGED):
        key = record.get(kind, {}).get(drops.MATERIAL)
        if key:
            keys.add(key)
    return sorted(keys)


def notebook(data, *, fields=None, materials=None):
    entries = []
    for species, record in sorted(data.get(drops.EVIDENCE, {}).items()):
        required = record.get(REQUIRED, ALL)
        region = record.get(OBSERVATION, {}).get(REGION)
        field = (fields or {}).get(region, {})
        # 전투만 기록한 종은 관찰 지역이 없다. 공통 종 목록에서 이름만 읽고 관찰 실적은 만들지 않는다.
        names = record.get(NAMES)
        if not names:
            definition = field.get(SPECIES, {}).get(species)
            if not definition:
                definition = next((area[SPECIES][species] for area in (fields or {}).values()
                                   if species in area.get(SPECIES, {})), {})
            names = translated_name(definition, species)
        samples = sample_materials(record)
        labels = {key: translated_name((materials or {}).get(key, {}), key)
                  for key in sorted(set(samples).union(record.get(LOOT, {})))}
        entries.append(dict(speciesId=species, nameTranslations=names, materialNames=labels,
                            observedActions=sorted(record.get(SEEN, {})),
                            mapNames=field.get(MAP_VIEW, {}).get(NAMES),
                            mapId=record.get(OBSERVATION, {}).get(REGION), required=list(required),
                            confirmed=[key for key in required if record.get(key)],
                            complete=complete(record), reportedAt=record.get(REPORTED),
                            undamaged=bool(record.get(drops.UNDAMAGED)),
                            sampleMaterials=samples, materials=sorted(record.get(LOOT, {})),
                            mutations=sorted(record.get(MUTATIONS, {})), effects=sorted(record.get(EFFECTS, {}))))
    return entries
