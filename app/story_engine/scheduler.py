"""발생 예약은 진행 시스템에 저장하고 여기서는 결정 가능한 실행 순서만 반환한다."""
from dataclasses import dataclass

from .compiler import CompiledStoryScene
from .player import matches_story_condition


@dataclass(frozen=True)
class StorySceneReservation:
    story_id: str
    scene_id: str
    variant: str
    graph_hash: str

    @classmethod
    def from_compiled_scene(cls, compiled_story_scene: CompiledStoryScene):
        current_scene_header = compiled_story_scene.header
        return cls(current_scene_header['storyId'], current_scene_header['sceneId'],
                   current_scene_header.get('variant', ''), compiled_story_scene.digest)


def schedule_story_scenes(compiled_story_scenes, pending_scene_reservations, *, trigger, facts, completed, busy):
    """서버가 확정한 계기만 접수한다. 완료 키는 개정과 독립된 (스토리, 장면, 변형)이다."""
    current_scene_catalog = {}
    for compiled_story_scene in compiled_story_scenes:
        current_reservation_key = StorySceneReservation.from_compiled_scene(compiled_story_scene)
        if current_reservation_key in current_scene_catalog:
            raise ValueError('같은 장면 개정이 중복 등록되었습니다.')
        current_scene_catalog[current_reservation_key] = compiled_story_scene.header
    pending_scene_keys = set(pending_scene_reservations)
    if pending_scene_keys - current_scene_catalog.keys():
        raise ValueError('예약된 대본 개정을 찾을 수 없습니다.')
    active_scene_priorities = {}
    seen_scene_variants = set()
    for current_scene_key, current_scene_header in current_scene_catalog.items():
        current_variant_key = (current_scene_key.story_id, current_scene_key.scene_id, current_scene_key.variant)
        if current_variant_key in seen_scene_variants:
            raise ValueError('같은 장면 변형에 두 개정이 지정되었습니다.')
        seen_scene_variants.add(current_variant_key)
        if current_variant_key in completed:
            pending_scene_keys.discard(current_scene_key)
            continue
        if current_scene_key not in pending_scene_keys and (trigger is None or current_scene_header.get('trigger') != trigger):
            continue
        if 'requires' in current_scene_header and not matches_story_condition(current_scene_header['requires'], facts):
            continue
        pending_scene_keys.add(current_scene_key)
        current_priority_value = current_scene_header.get('priority', 0)
        if current_priority_value in active_scene_priorities:
            raise ValueError(f'동시에 발생한 장면의 우선순위 충돌: {current_priority_value}')
        active_scene_priorities[current_priority_value] = current_scene_key
    selected_scene_key = None
    if not busy and active_scene_priorities:
        selected_scene_key = active_scene_priorities[max(active_scene_priorities)]
        pending_scene_keys.remove(selected_scene_key)
    return selected_scene_key, frozenset(pending_scene_keys)
