"""사각 격자의 거리와 인접 셀 진입 판정."""


def grid_distance(start, end):
    return abs(start["column"] - end["column"]) + abs(start["row"] - end["row"])


def permits_adjacent_step(start, end, surface):
    if grid_distance(start, end) != 1:
        return False
    for position in (start, end):
        if not (0 <= position["column"] < surface["columns"] and 0 <= position["row"] < surface["rows"]):
            return False
    return end not in surface.get("blocked", [])
