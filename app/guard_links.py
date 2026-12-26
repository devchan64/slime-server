"""호위는 인접한 생존 유닛 사이에서만 유지한다."""

from slime_engine.terrain import adjacent_height_step


def adjacent(battle, actor, target):
    a, b = actor["position"], target["position"]
    heights = battle["battlefield"]["elevations"]
    return adjacent_height_step(a, b, heights)


def release_broken_links(battle):
    for guard in battle["units"]:
        if not guard.get("protectingId"):
            continue
        ward = next((u for u in battle["units"] if u["id"] == guard["protectingId"]), None)
        if not ward or not guard["hp"] or not ward["hp"] or not adjacent(battle, guard, ward):
            guard.pop("protectingId")
            if ward and ward.get("protectedById") == guard["id"]:
                ward.pop("protectedById")
