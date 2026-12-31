"""프로세스별 worker 설정 heartbeat. 공개 채널의 작업자만 검사한다."""
import json
import os
from uuid import uuid4
from app.content_release import fingerprint, legacy_story_layout
from app.local_world_release import runtime_files
from app.story_live import story_structure
from app.story_release import STORY_PATH, unique_object


def worker_fingerprint(files: dict[str, bytes]) -> str:
    """준비 상태만 실행 중 교체 가능한 삽화 차이를 허용한다. 원본 발행 해시는 보존한다."""
    story = json.loads(files[STORY_PATH], object_pairs_hook=unique_object)
    structure = json.dumps(story_structure(story), sort_keys=True, separators=(",", ":")).encode()
    # 구버전 API와 worker가 함께 실행될 때도 같은 장면 구조는 같은 값으로 비교한다.
    return fingerprint(legacy_story_layout(files | {STORY_PATH: structure}))



CONFIG_LOADER_SCHEMA_VERSION = 27 if os.environ.get("SLIME_MAP_ASSET_ROOT") else 26
CONFIG_CONTENT_FINGERPRINT = worker_fingerprint(runtime_files())

# 로컬 실행기에서만 참여한다. 자동 리로드된 자식도 새로 읽은 지문으로 다시 검사한다.
if os.name == "posix":
    from app.game_map_session import CACHE, CONTENT_SESSION_ENV, SESSION_ENABLED, join_content_session

    if os.environ.get(CONTENT_SESSION_ENV) == SESSION_ENABLED:
        CONTENT_LEASE = join_content_session(CACHE, CONFIG_CONTENT_FINGERPRINT, CONFIG_LOADER_SCHEMA_VERSION)

WORKER_HEARTBEAT_MAX_AGE_SECONDS=10
WORKER_PROCESS_IDENTITY_VALUE="community:" + str(uuid4())


def record_worker_release_status(current_database_connection):
    current_database_connection.execute("""WITH current_clock AS MATERIALIZED (
        SELECT EXTRACT(EPOCH FROM clock_timestamp())::double precision AS observed_at
    ), expired_heartbeats AS (
        DELETE FROM game.worker_release_status USING current_clock
        WHERE starts_with(worker_id,'community:') AND worker_id<>%s AND seen<=observed_at-%s
    ) INSERT INTO game.worker_release_status(worker_id,config_sha256,loader_schema_version,seen)
      SELECT %s,%s,%s,observed_at FROM current_clock
      ON CONFLICT(worker_id) DO UPDATE SET config_sha256=EXCLUDED.config_sha256,
        loader_schema_version=EXCLUDED.loader_schema_version,seen=EXCLUDED.seen""",
        (WORKER_PROCESS_IDENTITY_VALUE,WORKER_HEARTBEAT_MAX_AGE_SECONDS,WORKER_PROCESS_IDENTITY_VALUE,CONFIG_CONTENT_FINGERPRINT,CONFIG_LOADER_SCHEMA_VERSION))


def read_worker_configuration_status(current_database_connection):
    return current_database_connection.execute("""WITH current_clock AS MATERIALIZED (
        SELECT EXTRACT(EPOCH FROM clock_timestamp())::double precision AS observed_at
    ) SELECT count(*) FILTER (WHERE config_sha256=%s AND loader_schema_version=%s) AS matching,
        count(*) FILTER (WHERE config_sha256<>%s OR loader_schema_version<>%s) AS mismatched,
        count(*) FILTER (WHERE config_sha256<>%s) AS content_mismatches,
        count(*) FILTER (WHERE loader_schema_version<>%s) AS schema_mismatches
      FROM game.worker_release_status,current_clock WHERE starts_with(worker_id,'community:') AND seen<=observed_at AND seen>observed_at-%s""",
        (CONFIG_CONTENT_FINGERPRINT, CONFIG_LOADER_SCHEMA_VERSION,
         CONFIG_CONTENT_FINGERPRINT, CONFIG_LOADER_SCHEMA_VERSION,
         CONFIG_CONTENT_FINGERPRINT, CONFIG_LOADER_SCHEMA_VERSION,
         WORKER_HEARTBEAT_MAX_AGE_SECONDS)).fetchone()
