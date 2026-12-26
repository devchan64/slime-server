"""스토리 재생본을 복원하고 해당 장면의 전투·지역 연결 정보를 반환한다."""

from app.story_continuation import restore_progress
from app.story_engine import start_story_playback
from app.story_live import LiveRelease

release = LiveRelease()


def current(data, snapshot=None):
    doc, graphs = snapshot or release()
    saved = data.get("garamPlayback")
    scene = saved["sceneId"] if saved else "opening"
    graph = graphs[scene]
    state = (
        restore_progress(saved, graph, (doc, graphs))
        if saved
        else start_story_playback(graph, "opening", facts={"openingPending": True})
    )
    return scene, graph, state, doc["scenes"][scene].get("bindings", {})
