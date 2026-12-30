"""채널 디렉터리의 맵 ID와 별개로 월드·시즌마다 독립된 실행 채널을 둔다."""
from copy import deepcopy
from app.domain import game_states, story_regions, world_season

PREFIX = "ow:"
WORLD = "worldId"
SEASON = "worldSeasonId"
FIRST_WORLD = "main"
FIRST_SEASON = "initial"


def scope(series):
    """운영 설정에서 정한 두 식별자를 생성 시점의 캐릭터와 채널에 고정한다."""
    identifiers = {WORLD: series.get(WORLD, FIRST_WORLD), SEASON: series.get(SEASON, FIRST_SEASON)}
    for value in identifiers.values():
        if not isinstance(value, str) or not value or not value.replace("-", "").isalnum():
            raise ValueError("월드와 시즌 식별자를 확인하세요.")
    return identifiers


def channel_prefix(data):
    return f"{PREFIX}{data[WORLD]}:{data[SEASON]}:"


def channel_for(data, map_id):
    if story_regions.is_world_player(data):
        return channel_prefix(data) + map_id
    return map_id


def accepts(data, channel_id):
    """범위가 누락된 전용 캐릭터를 스토리 채널로 자동 전환하지 않는다."""
    if data.get(story_regions.OPEN_WORLD):
        return bool(story_regions.is_world_player(data) and data.get(WORLD) and data.get(SEASON)
                    and channel_id.startswith(channel_prefix(data)))
    return not channel_id.startswith(PREFIX)


def initial_channels(worlds, series):
    """초기화 입력에서만 복제한다. 접속 중인 스토리 채널의 상태를 읽어 복사하지 않는다."""
    if series["serviceStatus"] != game_states.SERIES_OPEN:
        return worlds
    identifiers = scope(series)
    timing = {}
    if world_season.START in series:
        timing[world_season.END] = world_season.schedule(series)["endsAt"]
    result = dict(worlds)
    for map_id, template in worlds.items():
        channel = channel_prefix(identifiers) + map_id
        if channel in result or len(channel) > 100 or map_id.startswith(PREFIX):
            raise ValueError("월드 채널 식별자가 충돌하거나 너무 깁니다.")
        result[channel] = deepcopy(template) | identifiers | timing
    return result
