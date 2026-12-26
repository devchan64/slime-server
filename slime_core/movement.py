"""기존 호출 경로를 유지한다. 새 코드는 소유 모듈에서 직접 가져온다."""

from slime_engine.geometry import (
    grid_distance as grid_distance,
)
from slime_engine.terrain import (
    permits_adjacent_step as permits_adjacent_step,
)
