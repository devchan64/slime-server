"""반대 방향의 웨이포인트 쌍과 도착 위치를 검증한다."""

OPPOSITE_DIRECTION = {"west": "east", "east": "west", "north": "south", "south": "north"}


def validate_waypoint(definition, waypoint):
    x, y = waypoint["column"], waypoint["row"]
    columns, rows = definition["columns"], definition["rows"]
    boundaries = {"west": x == 0, "east": x == columns - 1,
                  "north": y == 0, "south": y == rows - 1}
    if not (0 <= x < columns and 0 <= y < rows and boundaries.get(waypoint["direction"], False)):
        raise ValueError("웨이포인트 방향과 경계 좌표가 일치하지 않습니다.")
    if dict(column=x, row=y) in definition["blocked"]:
        raise ValueError("웨이포인트는 통행 가능해야 합니다.")


def waypoint_arrival(source, waypoint, destination):
    validate_waypoint(source, waypoint)
    if waypoint["target"] != destination["id"]:
        raise ValueError("웨이포인트 목적 맵이 일치하지 않습니다.")
    matches = [p for p in destination["connections"] if p["id"] == waypoint["targetWaypointId"]]
    if len(matches) != 1:
        raise ValueError("목적 웨이포인트가 없거나 중복되었습니다.")
    arrival = matches[0]
    validate_waypoint(destination, arrival)
    if (arrival["direction"] != OPPOSITE_DIRECTION[waypoint["direction"]]
            or arrival["target"] != source["id"]
            or arrival["targetWaypointId"] != waypoint["id"]):
        raise ValueError("웨이포인트는 반대 방향으로 서로 연결되어야 합니다.")
    return dict(column=arrival["column"], row=arrival["row"])
