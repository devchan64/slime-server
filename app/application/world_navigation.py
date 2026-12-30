"""전용 캐릭터 한 명의 시즌별 목적지. 호출자가 명단을 잠그고 플레이어 버전과 영수증을 검사한다."""
from app import rule_codes
from app.domain import story_regions, world_channels
from app.rule_errors import require

DESTINATION = "worldDestination"
TARGET = "mapId"
REVISION = "revision"


def current(data):
    if not story_regions.is_world_player(data):
        return None
    saved = data.get(DESTINATION)
    if saved and all(saved.get(key) == data.get(key) for key in (world_channels.WORLD, world_channels.SEASON)):
        return dict(mapId=saved[TARGET], revision=saved[REVISION])
    return dict(mapId=None, revision=0)


def replace(data, target, expected_revision):
    existing = current(data)
    require(existing is not None, rule_codes.INVALID_STATE, "전용 캐릭터에서만 목적지를 지정하세요.", 403)
    require(existing[REVISION] == expected_revision, rule_codes.STATE_CHANGED, "목적지를 다시 확인하세요.", 409)
    if target != existing[TARGET]:
        data[DESTINATION] = dict(world_channels.scope(data), mapId=target, revision=expected_revision + 1)
    return current(data)


def arrive(data, map_id, departure):
    """도착 처리 전 목적지가 바뀌었거나 같은 목적지를 재지정했다면 새 지정을 유지한다."""
    if departure and departure[TARGET] == map_id and current(data) == departure:
        replace(data, None, departure[REVISION])


def route_origin(db, player):
    """캐릭터 잠금 중 실제 채널의 지도를 확인하고 경로 계산에 쓸 시작 좌표를 고정한다."""
    from app.application.world_access import require_current_world
    from app.domain import game_states
    from slime_engine.geometry import point

    require_current_world(player)
    row = db.execute("SELECT map_definition_id FROM game.channel_directory WHERE channel_id=%s",
                     (player["channel"],)).fetchone()
    data = player["data"]
    require(row and data["mode"] == game_states.PLAYER_FIELD, rule_codes.INVALID_STATE, "필드에서 길을 확인하세요.")
    return row["map_definition_id"], point(data["position"])
