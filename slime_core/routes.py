"""기존 호출 경로를 유지한다. 새 코드는 소유 모듈에서 직접 가져온다."""

from slime_engine.routes import (
    deque as deque,
    make_route_finder as make_route_finder,
)
