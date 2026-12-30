"""계정 의상 지급과 월드 접근 조건을 함께 검증한다."""

from app.application.story_completion import (
    DEVELOPER_CHECKPOINT, SEASON_FIELD, completion_records,
    required_scenes as required_scenes, garam_completed as garam_completed,
    unlocks_character_stories as unlocks_character_stories,
)

from psycopg.types.json import Jsonb

from app import rule_codes
from app.application import world_points
from app.account_ownership import account_owner
from app.costume_policy import policy
from app.rule_errors import require
from app.domain import game_states, story_regions


COSTUME_VALUE = "valueP"


def access(player):
    series, _ = policy()
    require(
        series["serviceStatus"] == game_states.SERIES_OPEN,
        rule_codes.WORLD_SERIES_PREPARING,
        "오픈월드는 준비 중입니다.",
        403,
    )
    result = world_qualification(player)
    require(result["unlocked"], rule_codes.WORLD_SERIES_LOCKED, "캐릭터를 확인하세요.", 403)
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
    """스토리 완료 여부는 시작 포인트에만 반영한다."""
    series, _ = policy()
    data = player["data"]
    season = data.get(SEASON_FIELD)
    status = series["serviceStatus"]
    result = dict(seasonId=season, serviceStatus=status, qualified=False, unlocked=False,
                  remaining=[], progress=None, reason=SERIES_UNAVAILABLE)
    if data.get(story_regions.OPEN_WORLD):
        result.update(qualified=True, unlocked=status == game_states.SERIES_OPEN, reason=None)
        return result
    if season not in world_points.STORIES or DEVELOPER_CHECKPOINT in data or story_regions.REGION_REVIEW in data:
        result.update(reason=SERIES_UNVERIFIED)
        return result
    result.update(qualified=True, unlocked=status == game_states.SERIES_OPEN, reason=None)
    if season in story_regions.EXTRA_STORIES:
        result[world_points.POINTS] = world_points.extra_points(data, season)
        return result
    result[world_points.POINTS] = world_points.points()
    spec = series["seasons"].get(season)
    if not spec or not spec["episodes"] or not spec["sceneCount"]:
        return result
    _, _, completed, required = completion_records(player, spec)
    count = len(completed.intersection(required))
    start = 0
    for episode in spec["episodes"]:
        end = episode["end"]
        if not completed.issuperset(required[start:end]):
            result["remaining"].append(dict(id=episode["id"], ko=episode["ko"], en=episode["en"]))
        start = end
    consecutive = next((i for i, scene in enumerate(required) if scene not in completed), len(required))
    result[world_points.POINTS] = world_points.points(consecutive, len(required), garam=True)
    result.update(progress=dict(number=spec["number"], storyId=spec["storyId"], completed=count,
                                total=len(required), percent=count * 100 // len(required),
                                endingReached=required[-1] in completed))
    return result
