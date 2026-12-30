"""의상 지급과 시즌 서비스에서 같은 공개 설정을 읽는다."""

import json
from functools import lru_cache

import yaml

from app.local_world_release import SERIES_FILE, runtime_files


@lru_cache(maxsize=1)
def policy():
    files = runtime_files()
    return json.loads(files[SERIES_FILE]), yaml.safe_load(files["ledger/items/costumes.yaml"])[
        "data"
    ]
