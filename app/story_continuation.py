"""이전 공개본의 진행 중 위치와 완료 위치를 확장된 장면에 연결한다."""

from app import story_codes as codes
from app.story_speaker_revisions import SPEAKER_REVISIONS
from app.story_engine import StoryPlaybackState, advance_story_playback, start_story_playback

GRAPH_HASH = "graph_hash"
SCENE_ID = "sceneId"
EXECUTION_ID = "execution_id"

# 관측 순서 선택 직후 두 방문 단계가 추가됐다. 기존 대사까지 진행한 저장은 되감지 않는다.
OBSERVATION_SCENE = "CS-GARAM-SC0261"
OBSERVATION_PREVIOUS = (
    "80fcd2bf7d8eecc50e6cdf422375e6662ab10a39ddab95f1daa236c61d310c88",
    "eac097811da00829353e5f04bf9fedf8d9122de100eff7eab1ae1dfaf905d2c9",
)
OBSERVATION_GRAPH = "27b9e893c04f7dd13a9cd6cf6c797e98cdc73532cb59dd78e4c0ad351d68cfd5"
NEW_VISITS = ("visitLow", "visitHigh")
STEP_ID = "step_id"

EPISODE_END = "CS-GARAM-SC0033"
NEXT_SCENE = "CS-GARAM-SC0034"
# 공개 7슬롯 대본의 컴파일 해시. 삽화 교체는 이 값에 영향을 주지 않는다.
RELEASED_GRAPH = "2bc7ee71ed3b4bff22178da20abaa1ce35d99a54010178f4e2d99941adcd35d5"
END_STEP = "end"
PREPARATION = "step-07"
FORMATION = "step-08"
ARRIVAL = "step-09"
CONFIRM_FORMATION = "CONFIRM_FORMATION"
ARRIVE = codes.ARRIVE
INTERACT = codes.INTERACT
PREPARATION_CHOICE = f"{EPISODE_END}/{PREPARATION}"
COMPLETION_SEQUENCE = 11

SECOND_END = "CS-GARAM-SC0069"
THIRD_START = "CS-GARAM-SC0070"
SECOND_DIGEST = "2d4afe9b0929697bb91a935f4adf80634ef0b74b7a0b2cb20fc84062d165f2ff"
SECOND_CHOICE = "next"
APPROVED = codes.EVENT_APPROVED
CHOICE = codes.EVENT_CHOICE
SAY = codes.SAY
CONTINUE = codes.EVENT_CONTINUE


def restore_progress(saved, graph, snapshot):
    """조회는 저장본을 유지한다. 위치와 행동 검사를 통과한 advance에서만 새 체크포인트를 쓴다."""
    checkpoint = saved["checkpoint"]
    # 해당 장면의 화자 변경 이력에 등록된 구판 저장만 허용한다. 원래 위치 검사는 유지하고 조회 시 저장본은 수정하지 않는다.
    scene = saved[SCENE_ID]
    if (scene == OBSERVATION_SCENE and graph.digest == OBSERVATION_GRAPH
            and checkpoint[EXECUTION_ID] == scene and checkpoint[GRAPH_HASH] in OBSERVATION_PREVIOUS
            and checkpoint[STEP_ID] not in NEW_VISITS):
        return StoryPlaybackState.restore_story_checkpoint(graph, dict(checkpoint, graph_hash=graph.digest))
    revisions = SPEAKER_REVISIONS.get(scene)
    if (revisions and graph.digest == revisions[-1] and checkpoint[GRAPH_HASH] in revisions[:-1]
            and checkpoint[EXECUTION_ID] == scene):
        return StoryPlaybackState.restore_story_checkpoint(graph, dict(checkpoint, graph_hash=graph.digest))
    if (saved["sceneId"] == SECOND_END and checkpoint["graph_hash"] == SECOND_DIGEST
            and graph.digest != SECOND_DIGEST):
        return resume_second_episode(saved, graph)
    if (saved["sceneId"] != EPISODE_END or checkpoint["graph_hash"] != RELEASED_GRAPH
            or graph.digest == RELEASED_GRAPH):
        return StoryPlaybackState.restore_story_checkpoint(graph, checkpoint)

    if checkpoint["completed"] is False:
        return restore_unfinished(saved, graph, snapshot)
    validate_previous_completion(saved, checkpoint)
    validate_continuation_path(saved, graph, snapshot)
    # 이전 마지막 입력은 10번이다. 완료 시 증가한 11번으로 시작해 이전 요청을 재사용하지 않는다.
    return StoryPlaybackState(EPISODE_END, graph.digest, FORMATION, sequence=COMPLETION_SEQUENCE)


def restore_unfinished(saved, graph, snapshot):
    """구판에서 실제 도달할 수 있던 순번과 선택만 허용한다. 종료 확인 직전이면 편성으로 잇는다."""
    checkpoint = saved["checkpoint"]
    completed = saved.get("completedScenes", [])
    if (checkpoint["execution_id"] != EPISODE_END or not isinstance(completed, list)
            or EPISODE_END in completed or NEXT_SCENE in completed
            or checkpoint["finished_children"] not in ([], ())):
        raise ValueError("이전 장면 진행 기록이 일치하지 않습니다.")

    cursor = graph.header["entry"]
    for sequence in range(COMPLETION_SEQUENCE):
        if checkpoint["step_id"] == cursor and checkpoint["sequence"] == sequence:
            if cursor == END_STEP:
                validate_continuation_path(saved, graph, snapshot)
                cursor = FORMATION
            updated = dict(checkpoint, graph_hash=graph.digest, step_id=cursor)
            return StoryPlaybackState.restore_story_checkpoint(graph, updated)
        if cursor == PREPARATION:
            validate_continuation_path(saved, graph, snapshot)
            choice = saved["choices"][PREPARATION_CHOICE]
            cursor = next(item["next"] for item in graph.steps[cursor]["options"] if item["id"] == choice)
        elif cursor == END_STEP:
            break
        else:
            cursor = graph.steps[cursor]["next"]
            if cursor == FORMATION:
                cursor = END_STEP
    raise ValueError("이전 장면의 순번 또는 선택 경로가 일치하지 않습니다.")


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


def resume_second_episode(saved, graph):
    """종료 연결만 바뀐 69번 장면을 실제 선택 경로로 재생해 저장 순번을 대조한다."""
    checkpoint = saved["checkpoint"]
    previous = StoryPlaybackState.restore_story_checkpoint(graph, dict(checkpoint, graph_hash=graph.digest))
    state = start_story_playback(graph, SECOND_END)
    if graph.steps[END_STEP]["nextScene"] != THIRD_START:
        raise ValueError("정착 현장 연결이 없습니다.")
    while state.sequence < previous.sequence and not state.completed:
        step = graph.steps[state.step_id]
        event, value = APPROVED, None
        if state.step_id == SECOND_CHOICE:
            event = CHOICE
            value = saved["choices"][f"{SECOND_END}/{SECOND_CHOICE}"]
        elif step["op"] == SAY:
            event = CONTINUE
        state = advance_story_playback(graph, state, request_id=state.current_request_id,
                                       event=event, value=value)
    completed = saved.get("completedScenes", [])
    if (state != previous or not isinstance(completed, list) or THIRD_START in completed
            or state.completed != (SECOND_END in completed)):
        raise ValueError("두 번째 이야기의 선택과 저장 단계가 일치하지 않습니다.")
    return state
