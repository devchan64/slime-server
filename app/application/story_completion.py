"""캐릭터 스토리 해금과 정식 장면 완료 기록을 판정한다."""
from functools import lru_cache

from app.costume_policy import policy
from app.domain import achievement_codes, story_regions

SEASON_FIELD = "achievementSeasonId"
DEVELOPER_CHECKPOINT = "developerStoryCheckpoint"


@lru_cache(maxsize=16)
def required_scenes(story_id, total):
    return tuple(f"{story_id}-SC{i:04}" for i in range(1, total + 1))


def completion_records(player, spec):
    data = player["data"]
    season = data[SEASON_FIELD]
    saved = data.get("garamPlayback") or {}
    completed = set(saved.get("completedScenes", []))
    story = data.get("storyPrologue")
    if (
        isinstance(story, dict)
        and story.get("storyId") == spec["storyId"]
        and not story.get("developerStoryReview")
        and (
            "developerRehearsalSource" not in story
            and story.get("completionScope") == dict(playerId=player["id"], seasonId=season)
        )
    ):
        completed.update(story.get("completedScenes", []))
    required = required_scenes(spec["storyId"], spec["sceneCount"])
    return saved, story, completed, required


REVIEW_GARAM_CLEAR = "reviewGaramClearOwner"


def unlocks_character_stories(player):
    """후속 캐릭터에만 로컬 클리어 등록을 인정한다. 업적과 지급 조건은 변경하지 않는다."""
    if not player:
        return False
    data = player["data"]
    if (data.get(SEASON_FIELD) != achievement_codes.INITIAL_SEASON or data.get(story_regions.OPEN_WORLD)
            or DEVELOPER_CHECKPOINT in data or story_regions.REGION_REVIEW in data):
        return False
    return data.get(REVIEW_GARAM_CLEAR) == player["id"] or garam_completed(player)


def garam_completed(player):
    """오픈월드 서비스 개방 여부와 독립적으로 가람 본편 전체 완료를 확인한다."""
    data = player["data"]
    if (data.get(SEASON_FIELD) != achievement_codes.INITIAL_SEASON or data.get(story_regions.OPEN_WORLD)
            or DEVELOPER_CHECKPOINT in data or story_regions.REGION_REVIEW in data):
        return False
    spec = policy()[0]["seasons"].get(achievement_codes.INITIAL_SEASON)
    if not spec or not spec["sceneCount"]:
        return False
    _, _, completed, required = completion_records(player, spec)
    return completed.issuperset(required)
