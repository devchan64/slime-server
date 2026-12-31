"""로컬 게임 API와 worker가 모두 종료될 때까지 같은 검증본을 유지한다."""
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import sys

from app.map_asset_source import (
    BACKEND_REPOSITORY_ROOT, MAP_ASSET_LOCK_PATH, MAP_ASSET_ROOT_DIRECTORY,
    MAP_LOCK_NAME, REVIEW_ENV, read_map_asset_lock_bytes,
)
from app.review_maps import prepare_snapshot, verify_bundle

CACHE = BACKEND_REPOSITORY_ROOT / ".local/dev-game/map-sessions"
START_GATE = "startup.lock"
SESSION = "active.lock"
CONTENT_SESSION = "content.lock"
CONTENT_SESSION_ENV = "SLIME_LOCAL_CONTENT_SESSION"
SESSION_ENABLED = "1"


def join_content_session(cache: Path, digest: str, schema: int):
    """실제 로드한 콘텐츠 지문으로 합류한다. 반환 핸들을 닫으면 참여가 끝난다."""
    identity = f"{schema}:{digest}"
    lease = (cache / CONTENT_SESSION).open("a+")
    try:
        with (cache / START_GATE).open("a") as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fcntl.flock(lease, fcntl.LOCK_SH)
                lease.seek(0)
                active = lease.read()
                if active != identity:
                    raise ValueError(
                        f"실행 중인 콘텐츠와 불일치 (기존={active}, 신규={identity}). "
                        "API와 worker를 모두 종료한 뒤 worker, API 순으로 시작하세요."
                    )
            else:
                lease.truncate(0)
                lease.write(identity)
                lease.flush()
                fcntl.flock(lease, fcntl.LOCK_SH)
        return lease
    except BaseException:
        lease.close()
        raise


def verified_directory(directory: Path) -> Path:
    data = read_map_asset_lock_bytes(directory / MAP_LOCK_NAME)
    if not directory.is_absolute() or sha256(data).hexdigest() != directory.name:
        raise ValueError("게임 지도 판본 경로와 잠금 해시가 다릅니다.")
    verify_bundle(directory, data)
    return directory


def select_snapshot(cache, lease, source, lock, requested):
    """기동을 직렬화한다. 기존 참여자가 있으면 발행 중인 원본을 읽지 않는다."""
    with (cache / START_GATE).open("a") as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fcntl.flock(lease, fcntl.LOCK_SH)
            active = verified_directory(Path(lease.read()))
            if requested is not None and requested.name != active.name:
                raise ValueError("실행 중인 게임과 요청한 지도 판본이 다릅니다.")
            return active

        selected = (verified_directory(requested) if requested is not None
                    else prepare_snapshot(source, lock, cache))
        lease.truncate(0)
        lease.write(str(selected))
        lease.flush()
        fcntl.flock(lease, fcntl.LOCK_SH)
        return selected


def launch(arguments, cache=CACHE, source=MAP_ASSET_ROOT_DIRECTORY, lock=MAP_ASSET_LOCK_PATH):
    """exec 이후에도 공유 잠금을 유지한다. 프로세스가 종료되면 OS가 해제한다."""
    requested = Path(os.environ[REVIEW_ENV]) if REVIEW_ENV in os.environ else None
    cache.mkdir(parents=True, exist_ok=True)
    with (cache / SESSION).open("a+") as lease:
        lease.seek(0)
        directory = select_snapshot(cache, lease, source, lock, requested)
        os.environ[REVIEW_ENV] = str(directory)
        os.environ[CONTENT_SESSION_ENV] = SESSION_ENABLED
        os.set_inheritable(lease.fileno(), True)
        print(f"game map snapshot={directory.name}", file=sys.stderr, flush=True)
        os.execv(sys.executable, [sys.executable, *arguments])


if __name__ == "__main__":
    launch(sys.argv[1:])
