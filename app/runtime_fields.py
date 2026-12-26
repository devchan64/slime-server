"""검증된 월드 캐시. 맵 경로가 없는 공개 샘플에서는 빈 등록표를 반환한다."""

import os
from functools import lru_cache

from app.postgres_game_world import load_worlds

MAP_ASSET_ROOT = "SLIME_MAP_ASSET_ROOT"


@lru_cache(maxsize=1)
def loaded_fields():
    fields = {}
    load_worlds(fields)
    return fields


def runtime_fields():
    return loaded_fields() if os.environ.get(MAP_ASSET_ROOT) else {}
