"""스토리별 지도 경계. 기존 캐릭터는 가람편이며 검수 전환은 로컬 관리자만 기록한다."""
from slime_engine.layout import CONNECTIONS, TARGET

GARAM = "garam"
TRACE = "trace"
SAENYEOK = "saenyeok"
FEINN = "feinn"
EXTRA_STORIES = (TRACE, SAENYEOK, FEINN)
STORY_ID = "characterStoryId"
REGION_REVIEW = "storyRegionReview"
OPEN_WORLD = "openWorldOnly"
GUARD_CENTERS = "guardCenters"
CITY_ID = "cityId"
NODE_ID = "id"
TRACE_PROGRESS = "traceProgress"
TRACE_SCENE = "scene"
HIGH_WATER = "52."
WATER_GATE = frozenset({"waterknot", "reed-knee"})
TRACE_MAPS = frozenset({
    "waterknot", "potpass", "moonstone-flat", "rope-bank", "reed-knee",
    "white-ledge", "upper-valley", "stone-slope", "first-hearth", "basket-road",
})


def map_story(map_id):
    from app.story_fields import owner
    return owner(map_id) or (TRACE if map_id in TRACE_MAPS else GARAM)


def current_story(data):
    review = data.get(REGION_REVIEW)
    if review is not None:
        return review[STORY_ID]
    if data.get(OPEN_WORLD):
        return None
    return data.get(STORY_ID, GARAM)


def belongs_to_story(data, map_id):
    story = current_story(data)
    from app.story_fields import owner
    dedicated = owner(map_id)
    if dedicated:
        return story == dedicated
    return story is None or story == map_story(map_id)


def closed_water_gate(data, origin, destination):
    """52장의 물문만 잠근다. 관리자 지역 검수와 다른 플레이어의 이동에는 영향이 없다."""
    scene = data.get(TRACE_PROGRESS, {}).get(TRACE_SCENE)
    return (current_story(data) == TRACE and REGION_REVIEW not in data
            and bool(scene) and scene.startswith(HIGH_WATER)
            and {origin, destination} == WATER_GATE)


def visible_map(data, node):
    """캐시된 지도 원본을 유지하고 같은 스토리의 통로와 경비센터만 노출한다."""
    def visible_destination(destination):
        return belongs_to_story(data, destination) and not closed_water_gate(
            data, node.get(NODE_ID), destination
        )

    view = dict(node)
    if CONNECTIONS in node:
        view[CONNECTIONS] = [gate for gate in node[CONNECTIONS] if visible_destination(gate[TARGET])]
    if GUARD_CENTERS in node:
        view[GUARD_CENTERS] = [
            guard for guard in node[GUARD_CENTERS] if visible_destination(guard[CITY_ID])
        ]
    return view
