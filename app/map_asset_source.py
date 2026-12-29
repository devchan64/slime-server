"""잠금 목록으로 검증한 에셋 저장소의 맵 원본을 직접 읽는다."""
import hashlib
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
import yaml

MAP_REPOSITORY = "slime-assets"
BACKEND_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
MAP_ASSET_ROOT_DIRECTORY = Path(os.environ.get('SLIME_MAP_ASSET_ROOT', str(BACKEND_REPOSITORY_ROOT.parent / MAP_REPOSITORY / 'assets/maps'))).resolve()
MAP_LOCK_NAME = "map-data.lock.yaml"
MAP_DIRECTORY = Path("assets/maps")
REVIEW_ENV = "SLIME_REVIEW_MAP_SNAPSHOT"
MAP_ASSET_LOCK_PATH = BACKEND_REPOSITORY_ROOT / MAP_LOCK_NAME
if REVIEW_ENV in os.environ:
    review_root = Path(os.environ[REVIEW_ENV])
    MAP_ASSET_ROOT_DIRECTORY = review_root / MAP_DIRECTORY
    MAP_ASSET_LOCK_PATH = review_root / MAP_LOCK_NAME
    if (not review_root.is_absolute() or MAP_ASSET_ROOT_DIRECTORY.resolve() != MAP_ASSET_ROOT_DIRECTORY
            or MAP_ASSET_LOCK_PATH.is_symlink()
            or hashlib.sha256(MAP_ASSET_LOCK_PATH.read_bytes()).hexdigest() != review_root.name):
        raise ValueError("검수 맵 경로 또는 잠금 해시가 잘못됐습니다.")
CURRENT_MAP_READ_CONTEXT = ContextVar('map_asset_read_context', default=None)


class MapLockChangedDuringRead(ValueError):
    """조회 시작과 종료 시점의 맵 잠금 내용이 다르다."""


class UniqueMapAssetLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        current_mapping_value = {}
        for current_key_node,current_value_node in node.value:
            current_key_value = self.construct_object(current_key_node,deep=deep)
            if not isinstance(current_key_value,str) or current_key_value in current_mapping_value:
                raise ValueError('맵 에셋 잠금 목록에 중복 또는 잘못된 키가 있습니다.')
            current_mapping_value[current_key_value] = self.construct_object(current_value_node,deep=deep)
        return current_mapping_value


def parse_map_asset_lock_bytes(current_lock_bytes):
    """맵 잠금의 모든 항목을 검증하고 경로별 해시를 반환한다."""
    current_lock_record=yaml.load(current_lock_bytes,Loader=UniqueMapAssetLoader)
    if not isinstance(current_lock_record,dict) or set(current_lock_record)!={'schema_version','repository','files'} or type(current_lock_record['schema_version']) is not int or current_lock_record['schema_version']!=1 or current_lock_record['repository'] != MAP_REPOSITORY:
        raise ValueError('맵 에셋 잠금 목록 계약 오류')
    if not isinstance(current_lock_record['files'],list) or not current_lock_record['files']:
        raise ValueError('맵 에셋 잠금 목록이 비어 있습니다.')
    current_lock_entries={}
    for current_file_record in current_lock_record['files']:
        if not isinstance(current_file_record,dict) or set(current_file_record)!={'path','sha256'} or not isinstance(current_file_record['path'],str) or not isinstance(current_file_record['sha256'],str):
            raise ValueError('맵 에셋 파일 기록 계약 오류')
        current_relative_path=Path(current_file_record['path'])
        if (current_relative_path.is_absolute() or current_relative_path.as_posix()!=current_file_record['path'] or current_relative_path.parts[:2]!=('assets','maps') or '..' in current_relative_path.parts or current_relative_path.suffix!='.yaml' or current_file_record['path'] in current_lock_entries or not re.fullmatch(r'[a-f0-9]{64}',current_file_record['sha256'])):
            raise ValueError('맵 에셋 경로 오류')
        current_lock_entries[current_file_record['path']]=current_file_record['sha256']
    return current_lock_entries


def read_map_asset_lock_bytes(current_lock_path):
    """잠금 파일을 링크 추종 없이 읽는다."""
    current_lock_descriptor=os.open(current_lock_path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        import stat
        if not stat.S_ISREG(os.fstat(current_lock_descriptor).st_mode):raise ValueError('맵 에셋 잠금은 일반 파일이어야 합니다.')
        with os.fdopen(current_lock_descriptor,'rb') as current_lock_stream:
            current_lock_descriptor=None
            return current_lock_stream.read()
    finally:
        if current_lock_descriptor is not None:os.close(current_lock_descriptor)


@contextmanager
def open_verified_map_read_snapshot(current_lock_path=MAP_ASSET_LOCK_PATH):
    """여러 원본의 조회에 하나의 잠금 내용을 적용하고 변경을 감지한다."""
    current_lock_path=Path(current_lock_path).absolute()
    current_existing_context=CURRENT_MAP_READ_CONTEXT.get()
    if current_existing_context is not None:
        if current_existing_context[0]!=current_lock_path:
            raise ValueError('맵 읽기 범위에서 다른 잠금을 사용할 수 없습니다.')
        yield current_existing_context
        return
    try:
        current_lock_bytes=read_map_asset_lock_bytes(current_lock_path)
        current_lock_entries=parse_map_asset_lock_bytes(current_lock_bytes)
    except (OSError,yaml.YAMLError) as current_lock_error:
        raise ValueError('맵 에셋 잠금을 확인할 수 없습니다.') from current_lock_error
    current_read_context=(current_lock_path,current_lock_bytes,current_lock_entries)
    current_context_token=CURRENT_MAP_READ_CONTEXT.set(current_read_context)
    try:
        yield current_read_context
        if read_map_asset_lock_bytes(current_lock_path)!=current_lock_bytes:
            raise MapLockChangedDuringRead('맵 에셋 잠금이 조회 중 변경됐습니다.')
    except OSError as current_lock_error:
        raise ValueError('맵 에셋 잠금을 확인할 수 없습니다.') from current_lock_error
    finally:
        CURRENT_MAP_READ_CONTEXT.reset(current_context_token)


def validate_map_asset_sources(map_source_root=MAP_ASSET_ROOT_DIRECTORY, map_lock_path=MAP_ASSET_LOCK_PATH):
    if map_lock_path.is_symlink():raise ValueError('맵 에셋 잠금 목록에 심볼릭 링크를 사용할 수 없습니다.')
    current_lock_entries=parse_map_asset_lock_bytes(read_map_asset_lock_bytes(map_lock_path))
    for current_relative_name,current_expected_hash in current_lock_entries.items():
        current_relative_path=Path(current_relative_name)
        current_source_path=map_source_root.joinpath(*current_relative_path.parts[2:])
        current_component_path=map_source_root
        for current_component_name in current_relative_path.parts[2:]:
            current_component_path=current_component_path/current_component_name
            if current_component_path.is_symlink():raise ValueError('맵 에셋 경로에 심볼릭 링크가 있습니다: '+str(current_component_path))
        if not current_source_path.resolve().is_relative_to(map_source_root.resolve()) or not current_source_path.is_file():
            raise ValueError('맵 에셋 원본 누락: '+str(current_source_path))
        if hashlib.sha256(current_source_path.read_bytes()).hexdigest()!=current_expected_hash:
            raise ValueError('맵 에셋 해시 불일치: '+str(current_source_path))
    actual_source_paths={'assets/maps/'+current_file_path.relative_to(map_source_root).as_posix() for current_file_path in map_source_root.rglob('*.yaml')}
    if actual_source_paths!=set(current_lock_entries):raise ValueError('맵 에셋 원본과 잠금 목록의 파일 집합 불일치')
    return set(current_lock_entries)


def read_verified_map_source_document(current_relative_name,map_source_root=MAP_ASSET_ROOT_DIRECTORY,map_lock_path=MAP_ASSET_LOCK_PATH):
    """잠긴 단일 맵 YAML을 링크 추종 없이 읽고 조회 시점의 해시를 확인한다."""
    import stat
    from contextlib import ExitStack
    if not isinstance(current_relative_name,str):raise ValueError('맵 에셋 상대 경로 오류')
    current_relative_path=Path(current_relative_name)
    if current_relative_path.is_absolute() or current_relative_path.as_posix()!=current_relative_name or '..' in current_relative_path.parts or current_relative_path.suffix!='.yaml':raise ValueError('맵 에셋 상대 경로 오류')
    try:
        current_read_context=CURRENT_MAP_READ_CONTEXT.get()
        if current_read_context is not None:
            if Path(map_lock_path).absolute()!=current_read_context[0]:raise ValueError('맵 읽기 범위에서 다른 잠금을 사용할 수 없습니다.')
            current_lock_bytes,current_lock_entries=current_read_context[1:]
        else:
            current_lock_bytes=read_map_asset_lock_bytes(map_lock_path)
            current_lock_entries=parse_map_asset_lock_bytes(current_lock_bytes)
        current_expected_hash=current_lock_entries.get('assets/maps/'+current_relative_name)
        if current_expected_hash is None:raise ValueError('잠금에 없는 맵 에셋입니다.')
        with ExitStack() as current_open_resources:
            current_directory_flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
            current_directory_descriptor=os.open(map_source_root,current_directory_flags)
            current_open_resources.callback(os.close,current_directory_descriptor)
            for current_component_name in current_relative_path.parts[:-1]:
                current_directory_descriptor=os.open(current_component_name,current_directory_flags,dir_fd=current_directory_descriptor)
                current_open_resources.callback(os.close,current_directory_descriptor)
            current_file_descriptor=os.open(current_relative_path.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=current_directory_descriptor)
            with os.fdopen(current_file_descriptor,'rb') as current_file_stream:
                current_before_stat=os.fstat(current_file_stream.fileno())
                if not stat.S_ISREG(current_before_stat.st_mode):raise ValueError('맵 에셋은 일반 파일이어야 합니다.')
                current_source_bytes=current_file_stream.read()
                current_after_stat=os.fstat(current_file_stream.fileno())
                current_path_stat=os.stat(current_relative_path.name,dir_fd=current_directory_descriptor,follow_symlinks=False)
                current_stat_identity=lambda current_stat_value:(current_stat_value.st_dev,current_stat_value.st_ino,current_stat_value.st_size,current_stat_value.st_mtime_ns,current_stat_value.st_ctime_ns)
                if current_stat_identity(current_before_stat)!=current_stat_identity(current_after_stat) or current_stat_identity(current_after_stat)!=current_stat_identity(current_path_stat):raise ValueError('맵 에셋이 조회 중 변경됐습니다.')
        if hashlib.sha256(current_source_bytes).hexdigest()!=current_expected_hash:raise ValueError('맵 에셋 해시 불일치')
        if read_map_asset_lock_bytes(map_lock_path)!=current_lock_bytes:raise MapLockChangedDuringRead('맵 에셋 잠금이 조회 중 변경됐습니다.')
        return yaml.load(current_source_bytes,Loader=UniqueMapAssetLoader)
    except (OSError,yaml.YAMLError) as current_source_error:
        raise ValueError('맵 에셋 원본이나 잠금을 확인할 수 없습니다.') from current_source_error
