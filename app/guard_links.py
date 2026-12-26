"""호위는 인접한 생존 유닛 사이에서만 유지한다."""

from app.postgres_game_world import distance, point


def adjacent(battle, actor, target):
    a, b = actor["position"], target["position"]
    heights = battle["battlefield"]["elevations"]
    return (
        distance(point(a), point(b)) == 1
        and abs(heights[a["row"]][a["column"]] - heights[b["row"]][b["column"]]) <= 1
    )


def release_broken_links(battle):
    for guard in battle["units"]:
        if not guard.get("protectingId"):
            continue
        ward = next((u for u in battle["units"] if u["id"] == guard["protectingId"]), None)
        if not ward or not guard["hp"] or not ward["hp"] or not adjacent(battle, guard, ward):
            guard.pop("protectingId")
            if ward and ward.get("protectedById") == guard["id"]:
                ward.pop("protectedById")
