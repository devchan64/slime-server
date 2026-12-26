"""기존 호출 경로를 유지한다. 새 코드는 소유 모듈에서 직접 가져온다."""

from app.domain.battle_footprint import (
    read_health_hundredths as read_health_hundredths,
    battle_unit_size as battle_unit_size,
    battle_unit_cells as battle_unit_cells,
    battle_blocked_anchors as battle_blocked_anchors,
)
