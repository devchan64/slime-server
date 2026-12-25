"""공개 종료 장면이 확장된 경우에만 이전 완료 위치를 다음 입력으로 연결한다."""

from app.story_engine import StoryPlaybackState

EPISODE_END = "CS-GARAM-SC0033"
NEXT_SCENE = "CS-GARAM-SC0034"
# 공개 7슬롯 대본의 컴파일 해시. 삽화 교체는 이 값에 영향을 주지 않는다.
RELEASED_GRAPH = "2bc7ee71ed3b4bff22178da20abaa1ce35d99a54010178f4e2d99941adcd35d5"
END_STEP = "end"
PREPARATION = "step-07"
FORMATION = "step-08"
ARRIVAL = "step-09"
CONFIRM_FORMATION = "CONFIRM_FORMATION"
ARRIVE = "arrive"
INTERACT = "interact"
PREPARATION_CHOICE = f"{EPISODE_END}/{PREPARATION}"
COMPLETION_SEQUENCE = 11


def restore_progress(saved, graph, snapshot):
    """조회는 저장본을 유지한다. 위치와 행동 검사를 통과한 advance에서만 새 체크포인트를 쓴다."""
    checkpoint = saved["checkpoint"]
    if (saved["sceneId"] != EPISODE_END or checkpoint["graph_hash"] != RELEASED_GRAPH
            or graph.digest == RELEASED_GRAPH):
        return StoryPlaybackState.restore_story_checkpoint(graph, checkpoint)

    validate_previous_completion(saved, checkpoint)
    validate_continuation_path(saved, graph, snapshot)
    # 이전 마지막 입력은 10번이다. 완료 시 증가한 11번으로 시작해 이전 요청을 재사용하지 않는다.
    return StoryPlaybackState(EPISODE_END, graph.digest, FORMATION, sequence=COMPLETION_SEQUENCE)


def validate_previous_completion(saved, checkpoint):
    completed = saved.get("completedScenes")
    if not isinstance(completed, list) or EPISODE_END not in completed or NEXT_SCENE in completed:
        raise ValueError("이전 장면 완료 목록이 일치하지 않습니다.")
    if (checkpoint["execution_id"] != EPISODE_END or checkpoint["step_id"] != END_STEP
            or checkpoint["completed"] is not True or checkpoint["paused"] is not False
            or checkpoint["finished_children"] not in ([], ())
            or type(checkpoint["sequence"]) is not int or checkpoint["sequence"] != COMPLETION_SEQUENCE):
        raise ValueError("이전 공개 종료 기록이 일치하지 않습니다.")


def validate_continuation_path(saved, graph, snapshot):
    """새 대본에서 선택 결과와 편성 사이에 다른 단계가 생기면 자동으로 건너뛰지 않는다."""
    document, graphs = snapshot
    bindings = document["scenes"][EPISODE_END]["bindings"]
    choice = saved["choices"][PREPARATION_CHOICE]
    steps = graph.steps
    formation = steps[FORMATION]
    arrival = steps[ARRIVAL]
    selected = next((item for item in steps[PREPARATION]["options"] if item["id"] == choice), None)
    if not selected or steps[selected["next"]].get("next") != FORMATION:
        raise ValueError("저장된 준비 선택이 편성 단계로 이어지지 않습니다.")
    if (formation["op"] != INTERACT or formation["action"] != CONFIRM_FORMATION
            or formation.get("at") != FORMATION or formation["next"] != ARRIVAL
            or not bindings["positions"][FORMATION] or not bindings["confirmations"][FORMATION]["party"]):
        raise ValueError("출발 편성 정보가 불완전합니다.")
    if (arrival["op"] != ARRIVE or not bindings["regions"][arrival["region"]]["position"]
            or arrival["next"] != END_STEP or steps[END_STEP]["nextScene"] != NEXT_SCENE
            or NEXT_SCENE not in graphs):
        raise ValueError("후속 편성 또는 도착 연결이 불완전합니다.")
