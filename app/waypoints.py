"""반대 방향의 웨이포인트 쌍과 도착 위치를 검증한다."""

from slime_engine.geometry import BLOCKED, point
from slime_engine.layout import CONNECTIONS, DIRECTION, OPPOSITE_DIRECTION, TARGET, on_edge
from slime_engine.terrain import contains

ID = "id"
TARGET_WAYPOINT = "targetWaypointId"


def validate_waypoint(definition, waypoint):
    x, y = point(waypoint)
    if not contains(definition, waypoint) or not on_edge(definition, waypoint, waypoint[DIRECTION]):
        raise ValueError("웨이포인트 방향과 경계 좌표가 일치하지 않습니다.")
    if dict(column=x, row=y) in definition[BLOCKED]:
        raise ValueError("웨이포인트는 통행 가능해야 합니다.")


def waypoint_arrival(source, waypoint, destination):
    validate_waypoint(source, waypoint)
    if waypoint[TARGET] != destination[ID]:
        raise ValueError("웨이포인트 목적 맵이 일치하지 않습니다.")
    matches = [p for p in destination[CONNECTIONS] if p[ID] == waypoint[TARGET_WAYPOINT]]
    if len(matches) != 1:
        raise ValueError("목적 웨이포인트가 없거나 중복되었습니다.")
    arrival = matches[0]
    validate_waypoint(destination, arrival)
    if (arrival[DIRECTION] != OPPOSITE_DIRECTION[waypoint[DIRECTION]]
            or arrival[TARGET] != source[ID]
            or arrival[TARGET_WAYPOINT] != waypoint[ID]):
        raise ValueError("웨이포인트는 반대 방향으로 서로 연결되어야 합니다.")
    x, y = point(arrival)
    return dict(column=x, row=y)
