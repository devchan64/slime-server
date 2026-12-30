"""기본 개발 게임 DB의 실행본에만 승인된 시즌과 발행 장비를 결합한다."""
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path

import yaml

from app.domain import game_states, world_channels, world_season
from app.story_release import unique_object
from app.content_release import ROOT, collect

SERIES_FILE = "deploy/world-series.json"
SETTINGS = Path(".local/dev-game/world-main.json")
LOCAL_DATABASE = {"DB_HOST": "127.0.0.1", "DB_PORT": "15433", "DB_NAME": "slime_dev"}
GAME_ROLES = {"slime_dev_owner", "slime_dev_api", "slime_dev_worker"}
ROLE = "DB_USER"
STAFF_RECORD = "starter"
STAFF_DIGEST = "starterSha256"
SEASON_KEYS = (world_channels.WORLD, world_channels.SEASON, world_season.START, world_season.VERSION)


@lru_cache(maxsize=1)
def local_settings(root):
    """실행 중 설정이 교체돼도 프로세스 단위로 한 판본을 유지한다."""
    path = root / SETTINGS
    if path.resolve() != path:
        raise ValueError("로컬 시즌 설정 경로에 링크를 사용할 수 없습니다.")
    if not path.exists():
        return None
    settings = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
    if set(settings) != {*SEASON_KEYS, STAFF_RECORD, STAFF_DIGEST}:
        raise ValueError("로컬 시즌 설정 항목을 확인하세요.")
    world_channels.scope(settings)
    world_season.schedule(settings)
    staff = json.dumps(settings[STAFF_RECORD], sort_keys=True, separators=(",", ":")).encode()
    if sha256(staff).hexdigest() != settings[STAFF_DIGEST]:
        raise ValueError("시작 장비 지문이 일치하지 않습니다.")
    return settings


def apply_local_world(root, files):
    """배포 원본은 그대로 두고 API와 worker의 설정 지문에 실제 지급 자료를 포함한다."""
    if os.getenv(ROLE) not in GAME_ROLES or any(os.getenv(k) != v for k, v in LOCAL_DATABASE.items()):
        return files
    settings = local_settings(root)
    if settings is None:
        return files

    from app.item_catalog import EQUIPMENT_INDEX, LEDGER_DATA, WORLD_STARTER
    from app.application.world_equipment import STAFF, CRAFT, checked_staff

    equipment_path = "ledger/items/" + EQUIPMENT_INDEX
    index = yaml.safe_load(files[equipment_path])
    starters = index[LEDGER_DATA].setdefault(WORLD_STARTER, {})
    staff = settings[STAFF_RECORD]
    if STAFF in starters and starters[STAFF] != staff:
        raise ValueError("기존 지급 장비와 개방 설정이 다릅니다.")
    starters[STAFF] = staff
    checked_staff({WORLD_STARTER: starters, CRAFT: {}})
    series = json.loads(files[SERIES_FILE], object_pairs_hook=unique_object)
    series.update({key: settings[key] for key in SEASON_KEYS}, serviceStatus=game_states.SERIES_OPEN)
    return files | {
        SERIES_FILE: json.dumps(series, ensure_ascii=False).encode(),
        equipment_path: yaml.safe_dump(index, allow_unicode=True).encode(),
    }


def runtime_files():
    """발행용 원본과 분리해 실행 시점의 시즌·장비와 worker 지문에만 적용한다."""
    return apply_local_world(ROOT, collect())
