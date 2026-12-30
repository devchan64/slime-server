"""세션이 유지되어도 월드 운영 상태와 현재 시즌은 요청마다 대조한다."""

from app import rule_codes
from app.domain import game_states, story_regions, world_channels
from app.rule_errors import require


def current_channel(player):
    data = player["data"]
    if not world_channels.accepts(data, player["channel"]):
        return False
    if not data.get(story_regions.OPEN_WORLD):
        return True

    from app.costume_policy import policy

    series = policy()[0]
    return series["serviceStatus"] == game_states.SERIES_OPEN and all(
        data.get(key) == value for key, value in world_channels.scope(series).items()
    )


def require_current_channel(player):
    require(current_channel(player), rule_codes.WORLD_UNAVAILABLE, "현재 채널과 시즌을 확인하세요.", 403)


def require_current_world(player):
    require(story_regions.is_world_player(player["data"]), rule_codes.WORLD_UNAVAILABLE,
            "오픈월드 전용 캐릭터가 필요합니다.", 403)
    require_current_channel(player)


SAVED_STATE = "state"
CHANNEL_ID = "id"


def replay_state(player, result):
    """같은 시즌의 이동 전 응답도 재사용한다. 이전 시즌의 위치·전투 정보는 다시 보내지 않는다."""
    from app.domain.player import CHANNEL

    require_current_channel(player)
    data = player["data"]
    channel = result.get(SAVED_STATE, {}).get(CHANNEL, {}).get(CHANNEL_ID)
    if data.get(story_regions.OPEN_WORLD) or channel:
        require(isinstance(channel, str) and world_channels.accepts(data, channel),
                rule_codes.STALE_STATE, "다른 월드 또는 시즌의 요청입니다. 현재 상태를 확인하세요.", 409)
    return result


def require_season_action(player, now):
    """명단과 필요한 대상 행의 잠금 및 기존 영수증 조회 뒤, 새 행동의 승인 시각을 검사한다."""
    if not player["data"].get(story_regions.OPEN_WORLD):
        return
    from app.costume_policy import policy
    from app.domain import world_season

    require_current_world(player)
    require(not player["data"].get(world_season.INHERITANCE), rule_codes.INVALID_STATE,
            "장비 승계 확인을 마친 뒤 입장하세요.", 409)
    data = player["data"]
    try:
        valid = (world_season.schedule(data) == world_season.schedule(policy()[0])
                 and world_season.active(data, now))
    except ValueError:
        valid = False
    require(valid, rule_codes.WORLD_SEASON_CLOSED, "현재 시즌의 신규 행동 접수가 종료되었습니다.", 409)
