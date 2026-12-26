"""기존 서버 호출부에서 사용하는 엔진 배치물 규칙을 다시 내보낸다."""

from slime_engine.billboard import POSITION
from slime_engine.field import CENTER_BARRIER_SIZE, OBJECTS, TEXTURE, field_blocked_edges, object_obstacles

__all__ = ["CENTER_BARRIER_SIZE", "OBJECTS", "POSITION", "TEXTURE", "field_blocked_edges", "object_obstacles"]
