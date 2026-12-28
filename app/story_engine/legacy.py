"""기존 대본의 단계 번호와 선택 응답 위치를 플레이어 커서로 왕복한다."""
from app import story_codes as codes
from functools import lru_cache
import json

from .compiler import compile_story_scene
from .player import FINISH_INSPECTION, StoryPlaybackState, advance_story_playback


# storyId 필드가 없던 구형 가람 저장본의 컴파일 결과를 보존한다.
LEGACY_STORY_ID = "CS-GARAM"
STORY_ID_FIELD = "storyId"
LEGACY_INSPECTION_FIELD = "inspect"


def compile_legacy_beats(current_scene_identifier, current_scene_beats, *, story_id=LEGACY_STORY_ID):
    if not isinstance(story_id, str) or not story_id.strip():
        raise ValueError("스토리 ID가 올바르지 않습니다.")
    # 워크플로가 같은 ID로 대본을 수정해도 예전 간선을 사용하지 않는다.
    return compile_serialized_beats(current_scene_identifier, json.dumps(current_scene_beats, ensure_ascii=False),
                                    story_id=story_id)


@lru_cache(maxsize=512)
def compile_serialized_beats(current_scene_identifier, serialized_scene_beats, *, story_id=LEGACY_STORY_ID):
    current_scene_beats = json.loads(serialized_scene_beats)
    compiled_scene_steps = []
    saved_cursor_map = {}

    def append_legacy_step(current_step_data, current_beat_index, active_choice_id=None,
                           response_line_index=0, awaiting_departure=False):
        compiled_scene_steps.append(current_step_data)
        saved_cursor_map[current_step_data['id']] = (
            current_beat_index, active_choice_id, response_line_index, awaiting_departure)

    for current_beat_index, current_scene_beat in enumerate(current_scene_beats):
        current_step_id = str(current_beat_index)
        next_step_id = str(current_beat_index + 1) if current_beat_index + 1 < len(current_scene_beats) else 'end'
        if isinstance(current_scene_beat, list):
            current_step_data = dict(op=codes.SAY, actor=current_scene_beat[0], text=current_scene_beat[1], next=next_step_id)
        elif 'choices' in current_scene_beat:
            current_choice_options = []
            for current_choice_id, current_choice_data in current_scene_beat['choices'].items():
                response_id_prefix = f'{current_step_id}/{current_choice_id}/'
                current_choice_options.append(dict(id=current_choice_id, label=current_choice_data['label'],
                                                   next=response_id_prefix + '0'))
                next_response_id = next_step_id
                if 'afterResponse' in current_choice_data:
                    current_followup_action = current_choice_data['afterResponse']
                    next_response_id = response_id_prefix + 'depart'
                    append_legacy_step(dict(id=next_response_id, op=codes.INTERACT, action=current_followup_action['action'],
                                            label=current_followup_action['label'], objective=current_followup_action['label'],
                                            next=next_step_id), current_beat_index, current_choice_id,
                                       len(current_choice_data['beats']) - 1, True)
                for response_line_index in reversed(range(len(current_choice_data['beats']))):
                    current_response_line = current_choice_data['beats'][response_line_index]
                    current_response_id = response_id_prefix + str(response_line_index)
                    append_legacy_step(dict(id=current_response_id, op=codes.SAY, actor=current_response_line[0],
                                            text=current_response_line[1], next=next_response_id),
                                       current_beat_index, current_choice_id, response_line_index)
                    next_response_id = current_response_id
            current_step_data = dict(op=codes.CHOICE, options=current_choice_options)
        elif LEGACY_INSPECTION_FIELD in current_scene_beat:
            current_step_data = dict(op=codes.INSPECT, targets=list(current_scene_beat[LEGACY_INSPECTION_FIELD]),
                                     finishLabel=current_scene_beat.get('finishLabel', '조사 완료'),
                                     objective=current_scene_beat.get('gate', '조사'), next=next_step_id)
        elif 'encounterId' in current_scene_beat:
            current_step_data = dict(op=codes.BATTLE, encounter=current_scene_beat['encounterId'],
                                     objective=current_scene_beat['gate'], victory=next_step_id,
                                     defeat=current_step_id, escape=current_step_id)
        elif current_scene_beat['action'] == codes.ACTION_ARRIVE:
            # 실제 영역과 지급 키는 원 대본의 장면·단계로 조회한다.
            current_step_data = dict(op=codes.ARRIVE, region=f'{current_scene_identifier}:{current_step_id}',
                                     objective=current_scene_beat['gate'], next=next_step_id)
        else:
            current_step_data = dict(op=codes.INTERACT, action=current_scene_beat['action'], label=current_scene_beat['label'],
                                     objective=current_scene_beat['gate'], next=next_step_id)
        append_legacy_step(dict(id=current_step_id, **current_step_data), current_beat_index)
    compiled_scene_steps.append(dict(id='end', op=codes.COMPLETE, nextScene=None))
    compiled_story_scene = compile_story_scene(dict(dslVersion=1, revision=1, storyId=story_id,
                                                    sceneId=current_scene_identifier, entry='0', steps=compiled_scene_steps))
    return compiled_story_scene, saved_cursor_map


def advance_legacy_cursor(current_scene_progress, current_scene_beats, requested_story_action, *, battle_won=False):
    current_scene_identifier = current_scene_progress['sceneId']
    compiled_story_scene, saved_cursor_map = compile_legacy_beats(
        current_scene_identifier, current_scene_beats,
        story_id=current_scene_progress.get(STORY_ID_FIELD, LEGACY_STORY_ID),
    )
    current_step_id = str(current_scene_progress['beatIndex'])
    if current_scene_progress.get('activeChoice'):
        response_step_id = 'depart' if current_scene_progress.get('awaitingDeparture') else str(current_scene_progress['responseIndex'])
        current_step_id += f"/{current_scene_progress['activeChoice']}/{response_step_id}"
    current_playback_state = StoryPlaybackState(current_scene_identifier, compiled_story_scene.digest, current_step_id)
    current_step_data = compiled_story_scene.steps[current_step_id]
    current_operation_name = current_step_data['op']
    if battle_won:
        current_input_event = codes.EVENT_BATTLE
        requested_story_action = codes.OUTCOME_VICTORY
    elif current_operation_name == codes.CHOICE:
        current_input_event = codes.EVENT_CHOICE
    elif current_operation_name == codes.SAY and requested_story_action == codes.ACTION_CONTINUE:
        current_input_event = codes.EVENT_CONTINUE
    elif requested_story_action == {codes.ARRIVE: codes.ACTION_ARRIVE, codes.INSPECT: FINISH_INSPECTION,
                                    codes.INTERACT: current_step_data.get('action')}.get(current_operation_name):
        current_input_event = codes.EVENT_APPROVED
    else:
        raise ValueError('현재 단계와 입력이 일치하지 않습니다.')
    # 기존 요청 원장과 전투 ID가 중복을 차단한다. 임시 커서는 별도로 저장하지 않는다.
    next_playback_state = advance_story_playback(compiled_story_scene, current_playback_state,
        request_id=current_playback_state.current_request_id, event=current_input_event, value=requested_story_action)
    return saved_cursor_map.get(next_playback_state.step_id)
