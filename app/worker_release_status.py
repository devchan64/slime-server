"""프로세스별 worker 설정 heartbeat. 공개 채널의 작업자만 검사한다."""
import os
from uuid import uuid4
from app.content_release import collect, fingerprint

CONFIG_LOADER_SCHEMA_VERSION = 27 if os.environ.get("SLIME_MAP_ASSET_ROOT") else 26
CONFIG_CONTENT_FINGERPRINT = fingerprint(collect())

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
        count(*) FILTER (WHERE config_sha256<>%s OR loader_schema_version<>%s) AS mismatched
      FROM game.worker_release_status,current_clock WHERE starts_with(worker_id,'community:') AND seen<=observed_at AND seen>observed_at-%s""",
        (CONFIG_CONTENT_FINGERPRINT,CONFIG_LOADER_SCHEMA_VERSION,CONFIG_CONTENT_FINGERPRINT,CONFIG_LOADER_SCHEMA_VERSION,WORKER_HEARTBEAT_MAX_AGE_SECONDS)).fetchone()
