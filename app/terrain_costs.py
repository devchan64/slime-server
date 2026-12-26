"""배포본에서 지형 비용을 읽고 클라이언트용 야외 비용만 분리한다."""

from collections.abc import Iterable, Mapping
from copy import deepcopy

import yaml
from slime_engine.battlefield import MOVEMENT_TILES
from slime_engine.terrain_costs import TerrainCosts, read_terrain_costs

TERRAIN_COST_LEDGER = "ledger/movement/terrain-costs.yaml"
BATTLE_COSTS = "battleCosts"
DOCUMENT_DATA = "data"


def release_costs(files: Mapping[str, bytes], *, field_tiles: Iterable[str] = ()) -> TerrainCosts:
    """호출자가 고정한 배포본만 읽는다. 비용 누락 시 월드나 전투를 만들기 전에 실패한다."""
    source = yaml.safe_load(files[TERRAIN_COST_LEDGER])[DOCUMENT_DATA]
    # 야외와 전투 모두 이 배포본의 walkable을 따른다. 전투 범례는 기존 저장 전투와 공유한다.
    return read_terrain_costs(
        source, field_tiles=field_tiles, battle_tiles=MOVEMENT_TILES.values(), blocked_tiles=None,
        required_base_ap=None,
    )


def field_cost_view(costs: TerrainCosts) -> dict:
    """야외 경로 안내에 전투 AP를 노출하지 않고 정산 규칙과 독립된 사본을 반환한다."""
    return dict(version=costs.version, rows=[
        dict(tileId=tile, fp=deepcopy(rule)) for tile, rule in costs.fp.items()
    ])
