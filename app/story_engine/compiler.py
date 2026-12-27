"""DSL v1을 검증하고 명시적 간선으로 연결한다. 외부 참조는 호출자가 제공한다."""
from app import story_codes as codes
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite
from types import MappingProxyType
from collections.abc import Mapping

from app.config_documents import read_unique_yaml_document

FIELD_DURATION_MS = "durationMs"
FIELD_ZOOM = "zoom"
FIELD_SKIPPABLE = "skippable"
FIELD_NEXT_SCENE = "nextScene"
REPEAT_ONCE = "once"
STORY_PRESENTATION_OPERATIONS = frozenset({
    codes.SHOW, codes.CAMERA, codes.APPEAR, codes.DISAPPEAR, codes.FACE, codes.EMOTE,
    codes.MOTION, codes.MOVE_VISUAL, codes.SOUND, codes.MUSIC, codes.FADE, codes.WAIT,
})
STORY_REQUIRED_FIELDS = {
    codes.SAY: 'actor text', codes.CHOICE: 'options', codes.BRANCH: 'cases fallback',
    codes.ARRIVE: 'region objective', codes.TRANSFER: 'transferId objective',
    codes.INSPECT: 'targets finishLabel objective', codes.INTERACT: 'action label objective',
    codes.HANDOFF: 'handoffId label objective', codes.MOVE_ACTOR: 'actor region objective',
    codes.JOIN: 'actor formationRef', codes.LEAVE: 'actor formationRef',
    codes.BATTLE: 'encounter objective victory defeat escape', codes.RECORD: 'recordRef',
    codes.REWARD: 'rewardRef', codes.COMPLETE: FIELD_NEXT_SCENE, codes.PARALLEL: 'children',
    codes.SHOW: 'asset durationMs', codes.CAMERA: 'focus durationMs', codes.APPEAR: 'actor anchor',
    codes.DISAPPEAR: 'actor', codes.FACE: 'actor direction', codes.EMOTE: 'actor expression',
    codes.MOTION: 'actor clip', codes.MOVE_VISUAL: 'actor path durationMs', codes.SOUND: 'asset',
    codes.MUSIC: 'action', codes.FADE: 'direction durationMs', codes.WAIT: FIELD_DURATION_MS,
}
STORY_OPTIONAL_FIELDS = {
    codes.MOTION: {FIELD_DURATION_MS},
    codes.SAY: {'portrait'},
    codes.EMOTE: {'portrait'},
    codes.ARRIVE: {'rewardRef', 'trigger'},
    codes.INTERACT: {'formationRef', 'recordVisibility'},
    codes.CAMERA: {'mode', FIELD_ZOOM},
    codes.MUSIC: {'asset'},
}
STORY_HEADER_FIELDS = set('dslVersion storyId revision sceneId entry steps'.split())
STORY_HEADER_OPTIONS = set('title location question prop entryRegion entryLabel variant requires trigger priority interruption repeat'.split())
STORY_COLLECTION_FIELDS = {'options', 'cases', 'targets', 'children', 'onConfirmRecords'}


@dataclass(frozen=True)
class CompiledStoryScene:
    header: Mapping
    steps: Mapping
    digest: str


def freeze_story_definition(current_source_value):
    if isinstance(current_source_value, dict):
        return MappingProxyType({key: freeze_story_definition(value) for key, value in current_source_value.items()})
    if isinstance(current_source_value, list):
        return tuple(freeze_story_definition(value) for value in current_source_value)
    return current_source_value


def require_story_text(current_field_value):
    if not isinstance(current_field_value, str) or not current_field_value.strip():
        raise ValueError('비어 있지 않은 문자열이 필요합니다.')


def validate_story_condition(current_condition_expression, current_depth_level=0):
    if not isinstance(current_condition_expression, dict) or current_depth_level > 32:
        raise ValueError('조건식 형식 또는 중첩 한도를 확인하세요.')
    if set(current_condition_expression) == {'fact', 'op', 'value'}:
        require_story_text(current_condition_expression['fact'])
        if (current_condition_expression['op'] not in (codes.CONDITION_EQ, codes.CONDITION_NE)
                or type(current_condition_expression['value']) not in (str, int, float, bool)):
            raise ValueError('잘못된 사실 비교식입니다.')
        return
    if len(current_condition_expression) != 1:
        raise ValueError('조건 연산자는 하나만 지정하세요.')
    condition_operation_name, condition_child_list = next(iter(current_condition_expression.items()))
    if condition_operation_name == codes.CONDITION_NOT:
        condition_child_list = [condition_child_list]
    elif condition_operation_name not in (codes.CONDITION_ALL, codes.CONDITION_ANY) or not isinstance(condition_child_list, list) or not condition_child_list:
        raise ValueError('잘못된 논리 조건입니다.')
    for current_child_expression in condition_child_list:
        validate_story_condition(current_child_expression, current_depth_level + 1)


def validate_story_step(current_step_data, *, parallel_child=False, check_reference=None):
    if not isinstance(current_step_data, dict):
        raise ValueError('단계는 매핑이어야 합니다.')
    current_operation_name = current_step_data.get('op')
    require_story_text(current_operation_name)
    if current_operation_name not in STORY_REQUIRED_FIELDS:
        raise ValueError(f'미지원 명령 {current_operation_name}')
    required_step_fields = {'op', 'id', *STORY_REQUIRED_FIELDS[current_operation_name].split()}
    allowed_step_fields = set(STORY_OPTIONAL_FIELDS.get(current_operation_name, ()))
    if current_operation_name in STORY_PRESENTATION_OPERATIONS | {codes.SAY, codes.PARALLEL}:
        allowed_step_fields.add(FIELD_SKIPPABLE)
    if parallel_child:
        if current_operation_name not in STORY_PRESENTATION_OPERATIONS | {codes.SAY}:
            raise ValueError('병렬 자식은 표시 명령만 허용합니다.')
    else:
        if current_operation_name not in (codes.CHOICE, codes.BRANCH, codes.BATTLE, codes.COMPLETE):
            required_step_fields.add('next')
        allowed_step_fields.update(('at', 'onConfirmRecords', 'findingsView', 'comparisonView'))
    missing_step_fields = required_step_fields - current_step_data.keys()
    unknown_step_fields = current_step_data.keys() - required_step_fields - allowed_step_fields
    if missing_step_fields or unknown_step_fields:
        raise ValueError(f'누락 {sorted(missing_step_fields)}, 미지원 {sorted(unknown_step_fields)}')
    for current_field_name, current_field_value in current_step_data.items():
        if current_field_name in STORY_COLLECTION_FIELDS:
            if not isinstance(current_field_value, list) or not current_field_value:
                raise ValueError(f'{current_field_name}: 빈 목록 또는 잘못된 형식')
        elif current_field_name == FIELD_DURATION_MS:
            if type(current_field_value) is not int or current_field_value <= 0:
                raise ValueError('durationMs는 양의 정수입니다.')
        elif current_field_name == FIELD_ZOOM:
            if type(current_field_value) not in (int, float) or not isfinite(current_field_value) or current_field_value <= 0:
                raise ValueError('zoom은 양수입니다.')
        elif current_field_name == FIELD_SKIPPABLE:
            if type(current_field_value) is not bool:
                raise ValueError('skippable은 불리언입니다.')
        elif current_field_name != FIELD_NEXT_SCENE or current_field_value is not None:
            require_story_text(current_field_value)
    if current_operation_name == codes.ARRIVE and current_step_data.get('trigger', 'enter') not in ('enter', 'exit'):
        raise ValueError('영역 조건은 enter 또는 exit입니다.')
    if current_operation_name == codes.CAMERA and current_step_data.get('mode', 'pan') not in ('pan', 'follow'):
        raise ValueError('카메라 모드 오류')
    if current_operation_name == codes.FADE and current_step_data['direction'] not in ('in', 'out'):
        raise ValueError('페이드 방향 오류')
    if current_operation_name == codes.MUSIC and (current_step_data['action'], 'asset' in current_step_data) not in (
            ('play', True), ('stop', False)):
        raise ValueError('음악 명령과 자산을 확인하세요.')
    for current_list_name in ('targets', 'onConfirmRecords'):
        current_item_list = current_step_data.get(current_list_name, [])
        for current_item_identifier in current_item_list:
            require_story_text(current_item_identifier)
        if len(set(current_item_list)) != len(current_item_list):
            raise ValueError(f'{current_list_name} 중복')
    if check_reference is not None:
        check_reference(current_step_data)
    if current_operation_name == codes.PARALLEL:
        occupied_output_slots = set()
        existing_child_identifiers = set()
        for current_child_step in current_step_data['children']:
            validate_story_step(current_child_step, parallel_child=True, check_reference=check_reference)
            if current_child_step['id'] in existing_child_identifiers:
                raise ValueError('병렬 자식 ID 중복')
            existing_child_identifiers.add(current_child_step['id'])
            child_operation_name = current_child_step['op']
            if child_operation_name in (codes.CAMERA, codes.SAY, codes.MUSIC, codes.FADE, codes.SHOW):
                current_output_slots = {child_operation_name}
            elif 'actor' in current_child_step:
                current_actor_identifier = current_child_step['actor']
                current_output_slots = {(current_actor_identifier, child_operation_name)}
                if child_operation_name in (codes.APPEAR, codes.DISAPPEAR):
                    current_output_slots = {(current_actor_identifier, name) for name in STORY_PRESENTATION_OPERATIONS}
            else:
                continue
            if current_output_slots & occupied_output_slots:
                raise ValueError('병렬 연출 제어 대상 충돌')
            occupied_output_slots.update(current_output_slots)
    if current_operation_name == codes.CHOICE:
        current_option_ids = set()
        for current_choice_option in current_step_data['options']:
            if not isinstance(current_choice_option, dict) or set(current_choice_option) != {'id', 'label', 'next'}:
                raise ValueError('선택지 형식 오류')
            for current_option_value in current_choice_option.values():
                require_story_text(current_option_value)
            current_option_ids.add(current_choice_option['id'])
        if len(current_option_ids) < 2 or len(current_option_ids) != len(current_step_data['options']):
            raise ValueError('서로 다른 선택지가 두 개 이상 필요합니다.')
        return {option['next'] for option in current_step_data['options']}
    if current_operation_name == codes.BRANCH:
        for current_branch_case in current_step_data['cases']:
            if not isinstance(current_branch_case, dict) or set(current_branch_case) != {'when', 'next'}:
                raise ValueError('조건 분기 형식 오류')
            validate_story_condition(current_branch_case['when'])
            require_story_text(current_branch_case['next'])
        return {current_step_data['fallback'], *(case['next'] for case in current_step_data['cases'])}
    if current_operation_name == codes.BATTLE:
        return {current_step_data[key] for key in codes.BATTLE_OUTCOMES}
    return {current_step_data['next']} if 'next' in current_step_data else set()


def collect_connected_steps(initial_step_ids, current_step_edges):
    pending_step_ids = list(initial_step_ids)
    reached_step_ids = set()
    while pending_step_ids:
        current_step_identifier = pending_step_ids.pop()
        if current_step_identifier not in reached_step_ids:
            reached_step_ids.add(current_step_identifier)
            pending_step_ids.extend(current_step_edges[current_step_identifier])
    return reached_step_ids


def compile_story_scene(current_scene_document, *, check_reference=None):
    """참조 검사 함수는 머리말 및 각 명령의 등록 ID가 잘못되면 ValueError를 발생시킨다."""
    if not isinstance(current_scene_document, dict) or not STORY_HEADER_FIELDS <= current_scene_document.keys():
        raise ValueError('필수 장면 머리말 누락')
    current_scene_header = deepcopy(current_scene_document)
    current_step_list = current_scene_header.pop('steps')
    if current_scene_header.keys() - STORY_HEADER_FIELDS - STORY_HEADER_OPTIONS:
        raise ValueError('미지원 장면 머리말')
    if (type(current_scene_header['dslVersion']) is not int or current_scene_header['dslVersion'] != 1
            or type(current_scene_header['revision']) is not int or current_scene_header['revision'] < 1
            or type(current_scene_header.get('priority', 0)) is not int
            or current_scene_header.get('repeat', REPEAT_ONCE) != REPEAT_ONCE
            or current_scene_header.get('interruption', 'checkpoint') not in ('checkpoint', 'finishPresentation')
            or ('entryRegion' in current_scene_header) != ('entryLabel' in current_scene_header)
            or not isinstance(current_step_list, list) or not current_step_list):
        raise ValueError('장면 버전·발생 정책·단계 형식 오류')
    for current_header_key in current_scene_header.keys() - {'requires', 'trigger', 'priority', 'dslVersion', 'revision'}:
        require_story_text(current_scene_header[current_header_key])
    if 'requires' in current_scene_header:
        validate_story_condition(current_scene_header['requires'])
    if 'trigger' in current_scene_header:
        current_trigger_data = current_scene_header['trigger']
        if (not isinstance(current_trigger_data, dict) or set(current_trigger_data) != {'kind', 'ref'}
                or current_trigger_data['kind'] not in ('region', 'interaction', 'objective', 'battle', 'scene')):
            raise ValueError('장면 발생 계기 오류')
        require_story_text(current_trigger_data['ref'])
    if check_reference is not None:
        check_reference(current_scene_header)
    compiled_step_map, forward_step_edges = {}, {}
    for current_step_index, current_step_data in enumerate(current_step_list):
        try:
            current_step_targets = validate_story_step(current_step_data, check_reference=check_reference)
            current_step_identifier = current_step_data['id']
            if current_step_identifier in compiled_step_map:
                raise ValueError(f'중복 단계 {current_step_identifier}')
        except ValueError as current_validation_error:
            raise ValueError(f"{current_scene_header['sceneId']} steps[{current_step_index}]: {current_validation_error}") from current_validation_error
        compiled_step_map[current_step_identifier] = current_step_data
        forward_step_edges[current_step_identifier] = current_step_targets
    reverse_step_edges = {key: set() for key in compiled_step_map}
    for current_step_identifier, current_step_targets in forward_step_edges.items():
        for current_target_identifier in current_step_targets:
            if current_target_identifier not in compiled_step_map:
                raise ValueError(f'{current_step_identifier}: 없는 단계 {current_target_identifier}')
            reverse_step_edges[current_target_identifier].add(current_step_identifier)
    current_entry_identifier = current_scene_header['entry']
    if current_entry_identifier not in compiled_step_map:
        raise ValueError('진입 단계가 없습니다.')
    if collect_connected_steps([current_entry_identifier], forward_step_edges) != compiled_step_map.keys():
        raise ValueError('도달 불가능한 단계가 있습니다.')
    terminal_step_ids = [key for key, step in compiled_step_map.items() if step['op'] == codes.COMPLETE]
    if collect_connected_steps(terminal_step_ids, reverse_step_edges) != compiled_step_map.keys():
        raise ValueError('종료 경로가 없는 단계가 있습니다.')
    # 입력을 기다리지 않는 분기만으로 되돌아오는 경로는 재생 전에 차단한다.
    immediate_step_ids = {key for key, step in compiled_step_map.items() if step['op'] == codes.BRANCH}
    while immediate_step_ids:
        remaining_step_ids = {key for key in immediate_step_ids if forward_step_edges[key] & immediate_step_ids}
        if remaining_step_ids == immediate_step_ids:
            raise ValueError('입력 없는 분기 순환')
        immediate_step_ids = remaining_step_ids
    current_digest_value = sha256(json.dumps(current_scene_document, ensure_ascii=False, sort_keys=True,
                                             allow_nan=False).encode()).hexdigest()
    return CompiledStoryScene(freeze_story_definition(current_scene_header), freeze_story_definition(compiled_step_map), current_digest_value)


def load_story_scene(current_document_path, *, check_reference=None):
    try:
        return compile_story_scene(read_unique_yaml_document(current_document_path), check_reference=check_reference)
    except ValueError as current_document_error:
        raise ValueError(f'{current_document_path}: {current_document_error}') from current_document_error
