"""검증된 게임 Compose 설정에서 격리된 Kubernetes 이관 후보를 만든다. 클러스터에는 쓰지 않는다."""
import argparse
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ("docker", "compose", "-f", "compose.postgres.yaml", "-f", "compose.release.yaml",
           "--profile", "active", "config", "--format", "json")
MIGRATION_COMPOSE = ("docker", "compose", "-f", "compose.migrate.yaml", "--profile",
                     "maintenance", "config", "--format", "json")
MIGRATION_OPTION = "--migration"
MIGRATION = "migrate"
MIGRATION_NAME = "game-migrate"
MIGRATION_COMMAND = ["python", "-m", "app.db"]
MIGRATION_KEY = "migration"
DB_LOCATION = {"DB_HOST", "DB_PORT", "DB_NAME"}
API = "api"
WORKER = "worker"
ROLES = {API: "game-api", WORKER: "game-worker"}
IMAGE = re.compile(r"[^@\s]+@sha256:[0-9a-f]{64}")
PASSWORD = "password"
SECRET_DIR = "/run/secrets"
TMP = "/tmp"
DB_USER = "DB_USER"
DB_PASSWORD_FILE = "DB_PASSWORD_FILE"
COMMON_SETTINGS = DB_LOCATION | {"APP_ENV", "SLIME_CHANNEL_CAPACITY", "SLIME_RESPAWN_MULTIPLIER", DB_PASSWORD_FILE}
API_SETTINGS = {"SLIME_SECURITY_MODE", "SLIME_REALTIME_ORIGINS"}
PORT = 18080
READY = "/readyz"
LIVE = "/healthz"
GRACE_SECONDS = 60
WORKER_COMMAND = ["python", "-m", "app.postgres_worker"]
CONFIGURED_COMMANDS = {API: None, WORKER: WORKER_COMMAND}
ACTIVE = "active"
VOLUME = "credentials"
SCRATCH = "scratch"


def checked_services(config: dict) -> dict:
    """알 수 없는 설정은 매니페스트로 복사하지 않는다. 비밀 파일은 열지 않는다."""
    services = config["services"]
    if services.keys() != ROLES.keys():
        raise ValueError("게임 API와 worker만 지원합니다.")
    api, worker = services[API], services[WORKER]
    if not IMAGE.fullmatch(api["image"]) or api["image"] != worker["image"]:
        raise ValueError("동일한 sha256 이미지가 필요합니다.")
    if worker.get("profiles") != [ACTIVE]:
        raise ValueError("worker 자동 기동을 차단해야 합니다.")
    for role, service in services.items():
        env = service["environment"]
        allowed = COMMON_SETTINGS | {DB_USER} | (API_SETTINGS if role == API else set())
        if env.keys() != allowed or env[DB_PASSWORD_FILE] != f"{SECRET_DIR}/{PASSWORD}":
            raise ValueError("환경변수 또는 비밀번호 파일 경로가 다릅니다.")
        if service.get("build") or service.get("volumes") or service.get("entrypoint"):
            raise ValueError("로컬 빌드, 호스트 볼륨, 진입점 변경은 지원하지 않습니다.")
        if service.get("command") != CONFIGURED_COMMANDS[role] or not service.get("read_only"):
            raise ValueError("명령 또는 읽기 전용 설정이 다릅니다.")
        if service["secrets"] != [{"source": f"{role}_password", "target": PASSWORD}]:
            raise ValueError("역할별 비밀 파일 연결을 확인하세요.")
    left, right = api["environment"], worker["environment"]
    if left[DB_USER] == right[DB_USER] or any(left[k] != right[k] for k in COMMON_SETTINGS):
        raise ValueError("공통 DB 설정과 역할 분리를 확인하세요.")
    if config["secrets"]["api_password"]["file"] == config["secrets"]["worker_password"]["file"]:
        raise ValueError("API와 worker 비밀번호 파일은 분리하세요.")
    return services


def pod_spec(name: str, service: dict, password_key: str) -> dict:
    """Compose의 명령은 이미지 CMD를 대체하므로 Kubernetes args로 전달한다."""
    container = {
        "name": name, "image": service["image"],
        "env": [{"name": key, "value": value} for key, value in service["environment"].items()],
        "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                            "capabilities": {"drop": ["ALL"]}},
        "volumeMounts": [{"name": VOLUME, "mountPath": SECRET_DIR, "readOnly": True},
                         {"name": SCRATCH, "mountPath": TMP}],
    }
    if name == ROLES[API]:
        container["ports"] = [{"containerPort": PORT}]
        container["readinessProbe"] = {"httpGet": {"path": READY, "port": PORT}, "timeoutSeconds": 4}
        container["startupProbe"] = {"httpGet": {"path": LIVE, "port": PORT}, "failureThreshold": 30}
        container["livenessProbe"] = {"httpGet": {"path": LIVE, "port": PORT}}
    else:
        container["args"] = service["command"]
    return {
        "automountServiceAccountToken": False,
        "terminationGracePeriodSeconds": GRACE_SECONDS,
        "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "fsGroup": 10001,
                            "seccompProfile": {"type": "RuntimeDefault"}},
        "containers": [container],
        "volumes": [{"name": SCRATCH, "emptyDir": {}},
                    {"name": VOLUME, "secret": {"secretName": name, "defaultMode": 0o440,
                     "items": [{"key": password_key, "path": password_key}]}}],
    }


def migration_job(config: dict, migration: dict) -> dict:
    """동일 DB와 이미지인지 확인하고 명시적으로 재개해야 실행되는 Job을 만든다."""
    services = checked_services(config)
    api = services[API]
    job = migration["services"][MIGRATION]
    env = job["environment"]
    if job["image"] != api["image"] or job["command"] != MIGRATION_COMMAND:
        raise ValueError("마이그레이션 이미지 또는 명령이 다릅니다.")
    if env.keys() != DB_LOCATION | {DB_USER, DB_PASSWORD_FILE} or any(
        env[k] != api["environment"][k] for k in DB_LOCATION
    ):
        raise ValueError("마이그레이션 DB 설정이 다릅니다.")
    source = migration["secrets"][MIGRATION_KEY]["file"]
    if source in {secret["file"] for secret in config["secrets"].values()}:
        raise ValueError("마이그레이션 비밀 파일을 분리하세요.")
    if env[DB_USER] in {service["environment"][DB_USER] for service in services.values()}:
        raise ValueError("마이그레이션 전용 DB 역할이 필요합니다.")
    if env[DB_PASSWORD_FILE] != f"{SECRET_DIR}/{MIGRATION_KEY}":
        raise ValueError("마이그레이션 비밀번호 파일 경로가 다릅니다.")
    pod = pod_spec(MIGRATION_NAME, job, MIGRATION_KEY)
    pod["restartPolicy"] = "Never"
    return {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": MIGRATION_NAME},
            "spec": {"suspend": True, "backoffLimit": 0, "template": {"spec": pod}}}


def deployment(role: str, service: dict) -> dict:
    """새 대상에서 명시적으로 활성화할 때까지 두 역할 모두 0개로 유지한다."""
    name = ROLES[role]
    labels = {"app": name}
    pod = pod_spec(name, service, PASSWORD)
    return {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name},
            "spec": {"replicas": 0, "strategy": {"type": "Recreate"},
                     "selector": {"matchLabels": labels},
                     "template": {"metadata": {"labels": labels}, "spec": pod}}}


def render(config: dict) -> dict:
    services = checked_services(config)
    items = [deployment(role, services[role]) for role in ROLES]
    items.append({"apiVersion": "v1", "kind": "Service", "metadata": {"name": ROLES[API]},
                  "spec": {"selector": {"app": ROLES[API]}, "ports": [{"port": PORT, "targetPort": PORT}]}})
    return {"apiVersion": "v1", "kind": "List", "items": items}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(MIGRATION_OPTION, action="store_true")
    options = parser.parse_args()
    model = json.loads(subprocess.check_output(COMPOSE, cwd=ROOT))
    if options.migration:
        maintenance = json.loads(subprocess.check_output(MIGRATION_COMPOSE, cwd=ROOT))
        result = migration_job(model, maintenance)
    else:
        result = render(model)
    print(json.dumps(result, ensure_ascii=False, indent=2))
