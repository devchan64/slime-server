"""검수 세션용 맵을 검증한 뒤 잠금 해시별로 한 번만 공개한다."""
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory

from app.map_asset_source import (
    MAP_ASSET_LOCK_PATH, MAP_ASSET_ROOT_DIRECTORY, MAP_DIRECTORY, MAP_LOCK_NAME,
    open_verified_map_read_snapshot, read_map_asset_lock_bytes, validate_map_asset_sources,
)


def verify_bundle(directory: Path, expected: bytes) -> None:
    lock = directory / MAP_LOCK_NAME
    maps = directory / MAP_DIRECTORY
    if maps.resolve() != maps or read_map_asset_lock_bytes(lock) != expected:
        raise ValueError("검수 맵 경로 또는 잠금이 변경됐습니다.")
    validate_map_asset_sources(maps, lock)


def prepare_snapshot(source: Path, lock: Path, cache: Path) -> Path:
    """복사 전후 원본을 대조한다. 실패하면 기존 검수본은 그대로 둔다."""
    cache = cache.resolve()
    cache.mkdir(parents=True, exist_ok=True)
    with open_verified_map_read_snapshot(lock) as (_, data, entries):
        destination = cache / sha256(data).hexdigest()
        validate_map_asset_sources(source, lock)
        if destination.exists():
            verify_bundle(destination, data)
            return destination
        with TemporaryDirectory(dir=cache) as temporary:
            staging = Path(temporary)
            (staging / MAP_LOCK_NAME).write_bytes(data)
            for name in entries:
                target = staging / name
                target.parent.mkdir(parents=True, exist_ok=True)
                copyfile(source / Path(name).relative_to(MAP_DIRECTORY), target)
            verify_bundle(staging, data)
            validate_map_asset_sources(source, lock)
            if read_map_asset_lock_bytes(lock) != data:
                raise ValueError("복사 중 맵 잠금이 변경됐습니다.")
            staging.rename(destination)
    return destination


if __name__ == "__main__":
    print(prepare_snapshot(MAP_ASSET_ROOT_DIRECTORY, MAP_ASSET_LOCK_PATH, Path(sys.argv[1])))
