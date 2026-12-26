"""의상 지급과 시즌 서비스에서 같은 공개 설정을 읽는다."""

import json
from functools import lru_cache

import yaml

from app.content_release import collect


@lru_cache(maxsize=1)
def policy():
    files = collect()
    return json.loads(files["deploy/world-series.json"]), yaml.safe_load(files["ledger/items/costumes.yaml"])[
        "data"
    ]
