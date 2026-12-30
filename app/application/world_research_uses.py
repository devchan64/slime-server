"""실제 표본 기록과 현재 월드의 도시 공방 목록을 대조한다. 비용 견적이나 재고를 생성하지 않는다."""
from app.domain import facility_codes, world_research, world_hunt_fields
from app.postgres_game_city import facilities, refining_catalog

FACILITIES = "facilities"
FACILITY_ID = "facilityId"
KIND = "kind"
CITY = "cityId"
ENTRIES = "entries"
COLLECTION = "collectionId"
OUTPUT = "outputMaterial"
INPUT = "inputQuantity"
CITIES = "cities"
USES = "processing"


def add_processing(notes, fields):
    """조회용 수첩 사본에만 표본별 결과물과 해당 등급을 지원하는 도시를 붙인다."""
    samples = {key for note in notes for key in note[world_hunt_fields.SAMPLE_MATERIALS]}
    if not samples:
        return
    workshops = facilities()
    uses = {key: {} for key in samples}
    for city, field in sorted(fields.items()):
        for building in field.get(FACILITIES, []):
            facility = building.get(FACILITY_ID)
            spec = workshops.get(facility, {})
            if spec.get(KIND) != facility_codes.WORKSHOP or spec.get(CITY) != city:
                continue
            for recipe in refining_catalog(facility)[ENTRIES]:
                key = recipe[COLLECTION]
                if key not in samples:
                    continue
                output = recipe[OUTPUT]
                target = output[world_hunt_fields.MATERIAL]
                row = uses[key].setdefault(target, dict(materialId=key, inputQuantity=recipe[INPUT],
                    outputNames=world_research.translated_name(output, target), cities=[]))
                names = field.get(world_research.MAP_VIEW, {}).get(world_research.NAMES)
                row[CITIES].append(names or dict(ko=city, en=city))
            break
    for note in notes:
        note[USES] = [row for key in note[world_hunt_fields.SAMPLE_MATERIALS] for row in uses[key].values()]
