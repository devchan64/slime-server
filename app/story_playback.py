"""스토리 재생본을 복원하고 해당 장면의 전투·지역 연결 정보를 반환한다."""

from app import story_codes
from app.story_continuation import SECOND_END, THIRD_START, SECOND_DIGEST, restore_progress
from app.story_engine import start_story_playback
from app.story_live import LiveRelease

release = LiveRelease()
CHOICES = "choices"
CHOICE_FACTS = "choiceFacts"
FIELD_FACTS = "fieldFacts"
REVIEW_FIELD_FACTS = "reviewFieldFacts"


def scene_facts(saved, bindings, *, review_fields=None):
    """검수 재생의 서버 지정 현장 값만 덮어쓴다. 플레이어가 기록한 선택이 항상 우선한다."""
    facts = dict(bindings.get(FIELD_FACTS, {}))
    if review_fields:
        for name, value in review_fields.items():
            if name in facts and type(value) is type(facts[name]):
                facts[name] = value
    choices = saved.get(CHOICES, {})
    for name, key in bindings.get(CHOICE_FACTS, {}).items():
        facts[name] = choices[key]
    return facts


def start_scene(snapshot, saved, scene, *, review_fields=None):
    doc, graphs = snapshot
    graph = graphs[scene]
    bindings = doc["scenes"][scene].get("bindings", {})
    facts = scene_facts(saved, bindings, review_fields=review_fields)
    state = start_story_playback(graph, scene, facts=facts)
    return scene, graph, state, bindings


def current(data, snapshot=None):
    doc, graphs = snapshot or release()
    saved = data.get("garamPlayback")
    scene = saved["sceneId"] if saved else story_codes.OPENING_SCENE
    graph = graphs[scene]
    state = (
        restore_progress(saved, graph, (doc, graphs))
        if saved
        else start_story_playback(graph, story_codes.OPENING_SCENE, facts={"openingPending": True})
    )
    if (scene == SECOND_END and state.completed and saved["checkpoint"]["graph_hash"] == SECOND_DIGEST
            and graph.digest != SECOND_DIGEST):
        return start_scene((doc, graphs), saved, THIRD_START)
    return scene, graph, state, doc["scenes"][scene].get("bindings", {})
