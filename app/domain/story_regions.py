"""스토리별 지도 경계. 기존 캐릭터는 가람편이며 검수 전환은 로컬 관리자만 기록한다."""
from collections.abc import Callable

from app.domain import game_states
from slime_engine.layout import CONNECTIONS, TARGET

GARAM = "garam"
TRACE = "trace"
SAENYEOK = "saenyeok"
FEINN = "feinn"
RIDGE = "dry-ridge"
TERRACE = "starwell-terrace"
WORLD_EXTENSION = frozenset((RIDGE, TERRACE))
EXTRA_STORIES = (TRACE, SAENYEOK, FEINN)
STORY_ID = "characterStoryId"
REGION_REVIEW = "storyRegionReview"
OPEN_WORLD = "openWorldOnly"
WORLD_SOURCE = "worldSourceStory"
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


def is_world_player(data):
    """지역 검수 중이거나 모드 표시만 있는 스토리 캐릭터에게 월드 권한을 주지 않는다."""
    return (data.get(OPEN_WORLD) is True and data.get(game_states.PLAY_MODE) == game_states.WORLD_STORY
            and REGION_REVIEW not in data)


def current_story(data):
    review = data.get(REGION_REVIEW)
    if review is not None:
        return review[STORY_ID]
    if is_world_player(data):
        return None
    return data.get(STORY_ID, GARAM)


def belongs_to_story(data, map_id, *, dedicated_story: str | None) -> bool:
    """스토리 전용 지역 중 월드에 연결한 두 지역만 전용 캐릭터에게도 공개한다."""
    story = current_story(data)
    if dedicated_story:
        return story == dedicated_story or (is_world_player(data) and dedicated_story == SAENYEOK
                                             and map_id in WORLD_EXTENSION)
    # 스토리 ID가 비어 있어도 월드 모드가 확인된 경우에만 양쪽 지도를 보여 준다.
    if story is None:
        return is_world_player(data)
    return story == (TRACE if map_id in TRACE_MAPS else GARAM)


def closed_water_gate(data, origin, destination):
    """52장의 물문만 잠근다. 관리자 지역 검수와 다른 플레이어의 이동에는 영향이 없다."""
    scene = data.get(TRACE_PROGRESS, {}).get(TRACE_SCENE)
    return (current_story(data) == TRACE and REGION_REVIEW not in data
            and bool(scene) and scene.startswith(HIGH_WATER)
            and {origin, destination} == WATER_GATE)


def visible_map(data, node, *, owner: Callable[[str], str | None]) -> dict:
    """캐시된 지도 원본을 유지하고 같은 스토리의 통로와 경비센터만 노출한다."""
    def visible_destination(destination):
        return belongs_to_story(data, destination, dedicated_story=owner(destination)) and not closed_water_gate(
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
