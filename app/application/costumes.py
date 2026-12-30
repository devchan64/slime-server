"""계정 의상 지급과 월드 접근 조건을 함께 검증한다."""

from functools import lru_cache

from psycopg.types.json import Jsonb

from app import rule_codes
from app.account_ownership import account_owner
from app.costume_policy import policy
from app.rule_errors import require
from app.domain import game_states, achievement_codes, story_regions


COSTUME_VALUE = "valueP"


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


def access(player):
    series, _ = policy()
    require(
        series["serviceStatus"] == game_states.SERIES_OPEN,
        rule_codes.WORLD_SERIES_PREPARING,
        "오픈월드는 준비 중입니다.",
        403,
    )
    data = player["data"]
    season = data.get(SEASON_FIELD)
    result = dict(
        seasonId=season,
        serviceStatus=game_states.SERIES_OPEN,
        qualified=True,
        unlocked=True,
        reason=None,
        remaining=[],
        progress=None,
    )
    if data.get("openWorldOnly") and data.get(game_states.PLAY_MODE) == game_states.WORLD_STORY:
        return result
    spec = series["seasons"].get(season)
    require(
        spec and spec["episodes"] and DEVELOPER_CHECKPOINT not in data,
        rule_codes.WORLD_SERIES_LOCKED,
        "스토리 완료 기록을 확인하세요.",
        403,
    )
    saved, story, completed, required = completion_records(player, spec)
    total = len(required)
    require(set(required) <= completed, rule_codes.WORLD_SERIES_LOCKED, "현재 스토리를 모두 완료하세요.", 403)
    result["progress"] = dict(
        number=spec["number"],
        storyId=spec["storyId"],
        completed=total,
        total=total,
        percent=100,
        endingReached=(
            saved.get("sceneId") == required[-1]
            or bool(
                story
                and story.get("stage") == game_states.STORY_COMPLETE
                and story.get("sceneId") == required[-1]
            )
        ),
    )
    return result


def allowed(player):
    data = player["data"]
    require(
        data.get("openWorldOnly") is True
        and data.get(game_states.PLAY_MODE) == game_states.WORLD_STORY
        and policy()[0]["serviceStatus"] == game_states.SERIES_OPEN,
        rule_codes.INVALID_STATE,
        "코스튬은 오픈월드 전용 캐릭터만 이용할 수 있습니다.",
        403,
    )


def public(spec):
    return {k: v for k, v in spec.items() if k != COSTUME_VALUE}


def receive(db, player, parcel, key, now):
    allowed(player)
    spec = policy()[1]["costumes"].get(key)
    require(spec, rule_codes.NOT_FOUND, "의상을 확인하세요.", 404)
    record = dict(source="parcel", parcelId=parcel, acquiredAt=now, definitionSnapshot=spec)
    inserted = db.execute(
        """INSERT INTO game.account_costumes(owner_id,costume_id,acquisition)
        VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING costume_id""",
        (account_owner(db, player["id"]), key, Jsonb(record)),
    ).fetchone()
    require(inserted, rule_codes.INVALID_STATE, "이미 보유한 의상입니다.")


def equip(db, player, key):
    allowed(player)
    data = player["data"]
    require(
        data["mode"] in (game_states.PLAYER_FIELD, game_states.PLAYER_LOBBY),
        rule_codes.INVALID_STATE,
        "전투를 종료하세요.",
    )
    rules = policy()[1]
    spec = rules["costumes"].get(key)
    require(spec, rule_codes.NOT_FOUND, "등록된 의상을 선택하세요.", 404)
    if key != rules["defaultCostumeId"]:
        row = db.execute(
            "SELECT acquisition FROM game.account_costumes WHERE owner_id=%s AND costume_id=%s",
            (account_owner(db, player["id"]), key),
        ).fetchone()
        require(row, rule_codes.COSTUME_NOT_OWNED, "보유한 의상만 착용할 수 있습니다.")
        spec = row["acquisition"]["definitionSnapshot"]
    require(
        (spec["designId"], spec["designVersion"]) == ("default", 1),
        rule_codes.COSTUME_UNSUPPORTED,
        "지원되지 않는 의상 디자인입니다.",
    )
    data["costumeAppearance"] = dict(
        costumeId=key,
        costumeVersion=spec["version"],
        designId=spec["designId"],
        designVersion=spec["designVersion"],
    )


STORY_MODE = "SEASON"
SERIES_INCOMPLETE = "INCOMPLETE"
SERIES_UNAVAILABLE = "CATALOG_UNAVAILABLE"
SERIES_UNVERIFIED = "UNVERIFIED"


def world_qualification(player):
    """서비스 공개 여부와 별도로 정식 플레이 기록만 판정한다. 전용 캐릭터는 생성 자격을 만들지 않는다."""
    series, _ = policy()
    data = player["data"]
    season = data.get(SEASON_FIELD)
    status = series["serviceStatus"]
    result = dict(seasonId=season, serviceStatus=status, qualified=False, unlocked=False,
                  remaining=[], progress=None, reason=SERIES_UNAVAILABLE)
    if data.get(story_regions.OPEN_WORLD):
        result.update(qualified=True, unlocked=status == game_states.SERIES_OPEN, reason=None)
        return result
    spec = series["seasons"].get(season)
    if not spec or not spec["episodes"] or not spec["sceneCount"]:
        return result
    if DEVELOPER_CHECKPOINT in data or story_regions.REGION_REVIEW in data or season != achievement_codes.INITIAL_SEASON:
        result.update(reason=SERIES_UNVERIFIED)
        return result
    _, _, completed, required = completion_records(player, spec)
    count = len(completed.intersection(required))
    start = 0
    for episode in spec["episodes"]:
        end = episode["end"]
        if not completed.issuperset(required[start:end]):
            result["remaining"].append(dict(id=episode["id"], ko=episode["ko"], en=episode["en"]))
        start = end
    qualified = count == len(required) and start == len(required)
    result.update(qualified=qualified, unlocked=qualified and status == game_states.SERIES_OPEN,
                  reason=None if qualified else SERIES_INCOMPLETE,
                  progress=dict(number=spec["number"], storyId=spec["storyId"], completed=count,
                                total=len(required), percent=count * 100 // len(required),
                                endingReached=required[-1] in completed))
    return result
