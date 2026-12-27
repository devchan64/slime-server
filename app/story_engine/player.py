"""게임 서버가 승인한 사건만 소비한다. 원본 상태는 변경하지 않는다."""
from app import story_codes as codes
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace

from .compiler import STORY_PRESENTATION_OPERATIONS, require_story_text


def matches_story_condition(current_condition_expression, confirmed_story_facts):
    if 'fact' in current_condition_expression:
        current_fact_name = current_condition_expression['fact']
        expected_fact_value = current_condition_expression['value']
        if current_fact_name not in confirmed_story_facts or type(confirmed_story_facts[current_fact_name]) is not type(expected_fact_value):
            raise ValueError(f'사실 누락 또는 타입 불일치: {current_fact_name}')
        return (confirmed_story_facts[current_fact_name] == expected_fact_value) == (current_condition_expression['op'] == codes.CONDITION_EQ)
    if codes.CONDITION_NOT in current_condition_expression:
        return not matches_story_condition(current_condition_expression[codes.CONDITION_NOT], confirmed_story_facts)
    condition_group_type = next(iter(current_condition_expression))
    evaluate_condition_group = all if condition_group_type == codes.CONDITION_ALL else any
    return evaluate_condition_group(matches_story_condition(child, confirmed_story_facts)
                                    for child in current_condition_expression[condition_group_type])


FINISH_INSPECTION = "FINISH_INSPECTION"


@dataclass(frozen=True)
class StoryPlaybackState:
    execution_id: str
    graph_hash: str
    step_id: str
    sequence: int = 0
    finished_children: tuple = ()
    completed: bool = False
    paused: bool = False

    @property
    def current_request_id(self):
        return f'{self.execution_id}:{self.sequence}'

    def save_story_checkpoint(self):
        return asdict(self)

    @classmethod
    def restore_story_checkpoint(cls, compiled_story_scene, saved_story_checkpoint):
        restored_story_state = cls(**{**saved_story_checkpoint, 'finished_children': tuple(saved_story_checkpoint['finished_children'])})
        validate_playback_state(compiled_story_scene, restored_story_state)
        return restored_story_state


def validate_playback_state(compiled_story_scene, current_playback_state):
    require_story_text(current_playback_state.execution_id)
    if (current_playback_state.graph_hash != compiled_story_scene.digest
            or current_playback_state.step_id not in compiled_story_scene.steps
            or type(current_playback_state.sequence) is not int or current_playback_state.sequence < 0
            or type(current_playback_state.completed) is not bool or type(current_playback_state.paused) is not bool):
        raise ValueError('재생 위치 또는 그래프 개정 불일치')
    current_step_data = compiled_story_scene.steps[current_playback_state.step_id]
    allowed_child_ids = {child['id'] for child in current_step_data.get('children', [])}
    if (current_step_data['op'] == codes.BRANCH
            or (current_playback_state.completed and current_step_data['op'] != codes.COMPLETE)
            or not set(current_playback_state.finished_children) <= allowed_child_ids
            or len(set(current_playback_state.finished_children)) != len(current_playback_state.finished_children)
            or (allowed_child_ids and len(current_playback_state.finished_children) == len(allowed_child_ids))):
        raise ValueError('저장된 단계 상태 오류')


def resolve_story_branches(compiled_story_scene, current_playback_state, confirmed_story_facts):
    current_step_data = compiled_story_scene.steps[current_playback_state.step_id]
    while current_step_data['op'] == codes.BRANCH:
        selected_step_identifier = next((case['next'] for case in current_step_data['cases']
                                         if matches_story_condition(case['when'], confirmed_story_facts)),
                                        current_step_data['fallback'])
        current_step_data = compiled_story_scene.steps[selected_step_identifier]
    return replace(current_playback_state, step_id=current_step_data['id'])


def start_story_playback(compiled_story_scene, current_execution_id, *, facts=None):
    require_story_text(current_execution_id)
    current_scene_header = compiled_story_scene.header
    if 'requires' in current_scene_header and not matches_story_condition(current_scene_header['requires'], facts or {}):
        raise ValueError('장면 선행 조건 미충족')
    return resolve_story_branches(compiled_story_scene, StoryPlaybackState(
        current_execution_id, compiled_story_scene.digest, current_scene_header['entry']), facts or {})


def copy_story_payload(current_source_value):
    if isinstance(current_source_value, Mapping):
        return {key: copy_story_payload(value) for key, value in current_source_value.items()}
    if isinstance(current_source_value, tuple):
        return [copy_story_payload(value) for value in current_source_value]
    return current_source_value


def request_story_operation(compiled_story_scene, current_playback_state):
    """서버 내부 판정용 요청이다. 공개 응답은 project_story_step으로만 구성한다."""
    validate_playback_state(compiled_story_scene, current_playback_state)
    if current_playback_state.paused or current_playback_state.completed:
        return None
    current_step_data = compiled_story_scene.steps[current_playback_state.step_id]
    return dict(requestId=current_playback_state.current_request_id, graphHash=compiled_story_scene.digest,
                storyId=compiled_story_scene.header['storyId'], sceneId=compiled_story_scene.header['sceneId'],
                step=copy_story_payload(current_step_data))


def project_story_step(compiled_story_scene, current_playback_state):
    """표시 가능한 현재 명령만 반환한다. 작업 정의와 결과 간선은 서버에 남긴다."""
    validate_playback_state(compiled_story_scene, current_playback_state)
    if current_playback_state.completed or current_playback_state.paused:
        return {'status': codes.COMPLETED if current_playback_state.completed else codes.PAUSED}
    current_step_data = compiled_story_scene.steps[current_playback_state.step_id]
    current_operation_name = current_step_data['op']
    current_public_view = {'op': current_operation_name, 'requestId': current_playback_state.current_request_id}
    if current_operation_name in STORY_PRESENTATION_OPERATIONS | {codes.SAY, codes.PARALLEL}:
        current_public_view['status'] = codes.WAIT_INPUT if current_operation_name == codes.SAY else codes.WAIT_ANIMATION
        current_public_view.update(copy_story_payload({key: value for key, value in current_step_data.items()
                                            if key not in ('id', 'next', 'at', 'onConfirmRecords', 'comparisonView', 'findingsView')}))
        if current_operation_name == codes.PARALLEL:
            current_public_view['children'] = [child for child in current_public_view['children']
                                                if child['id'] not in current_playback_state.finished_children]
    elif current_operation_name == codes.CHOICE:
        current_public_view.update(status=codes.WAIT_CHOICE, options=[
            dict(id=option['id'], label=option['label']) for option in current_step_data['options']])
    else:
        current_public_view['status'] = codes.WAIT_BATTLE if current_operation_name == codes.BATTLE else codes.WAIT_EVENT
        for current_field_name in ('objective', 'label', 'finishLabel', 'trigger'):
            if current_field_name in current_step_data:
                current_public_view[current_field_name] = current_step_data[current_field_name]
    return current_public_view


def advance_story_playback(compiled_story_scene, current_playback_state, *, request_id, event, value=None, facts=None):
    """approved, choice, battle은 어댑터가 검증한 결과다. 클라이언트 메시지를 직접 전달하지 않는다."""
    validate_playback_state(compiled_story_scene, current_playback_state)
    if request_id != current_playback_state.current_request_id or current_playback_state.completed:
        return current_playback_state
    if event == codes.EVENT_PAUSE:
        return replace(current_playback_state, paused=True)
    if current_playback_state.paused:
        return replace(current_playback_state, paused=False) if event == codes.EVENT_RESUME else current_playback_state
    current_step_data = compiled_story_scene.steps[current_playback_state.step_id]
    current_operation_name = current_step_data['op']
    next_step_identifier = current_step_data.get('next')
    if event == codes.EVENT_SKIP:
        if (current_operation_name not in STORY_PRESENTATION_OPERATIONS | {codes.SAY, codes.PARALLEL}
                or not current_step_data.get('skippable', True)
                or not all(child.get('skippable', True) for child in current_step_data.get('children', []))):
            raise ValueError('이 단계는 생략할 수 없습니다.')
    elif current_operation_name == codes.PARALLEL:
        parallel_child_ids = {child['id'] for child in current_step_data['children']}
        if event != codes.EVENT_CHILD or value not in parallel_child_ids:
            raise ValueError('잘못된 병렬 완료 신호')
        finished_child_ids = set(current_playback_state.finished_children) | {value}
        if finished_child_ids != parallel_child_ids:
            return replace(current_playback_state, finished_children=tuple(sorted(finished_child_ids)))
    elif current_operation_name == codes.CHOICE:
        next_step_identifier = next((option['next'] for option in current_step_data['options'] if option['id'] == value), None)
        if event != codes.EVENT_CHOICE or next_step_identifier is None:
            raise ValueError('허용되지 않은 선택')
    elif current_operation_name == codes.BATTLE:
        if event != codes.EVENT_BATTLE or value not in codes.BATTLE_OUTCOMES:
            raise ValueError('전투 정산이 필요합니다.')
        next_step_identifier = current_step_data[value]
    else:
        required_event_type = (codes.EVENT_CONTINUE if current_operation_name == codes.SAY else
                               codes.EVENT_SHOWN if current_operation_name in STORY_PRESENTATION_OPERATIONS else codes.EVENT_APPROVED)
        if event != required_event_type:
            raise ValueError(f'{required_event_type} 입력이 필요합니다.')
    next_playback_state = replace(current_playback_state, sequence=current_playback_state.sequence + 1,
                                  finished_children=(), completed=current_operation_name == codes.COMPLETE,
                                  step_id=next_step_identifier or current_playback_state.step_id)
    return resolve_story_branches(compiled_story_scene, next_playback_state, facts or {})
