"""스토리 완료 자격과 전용 월드의 계정 의상."""
from functools import lru_cache
import json

from fastapi import APIRouter, Depends
from psycopg.types.json import Jsonb
import yaml

from app.account_ownership import account_owner
from app.content_release import collect
from app.db import connect
from app.postgres_game_players import access_token, lock_roster
from app.rule_errors import require

router = APIRouter()


@lru_cache(maxsize=1)
def policy():
    files = collect()
    return json.loads(files["deploy/world-series.json"]), yaml.safe_load(files["ledger/items/costumes.yaml"])["data"]


def access(player):
    series, _ = policy()
    require(series["serviceStatus"] == "OPEN", "WORLD_SERIES_PREPARING", "오픈월드는 준비 중입니다.", 403)
    data = player["data"]
    season = data.get("achievementSeasonId")
    result = dict(seasonId=season, serviceStatus="OPEN", qualified=True, unlocked=True,
                  reason=None, remaining=[], progress=None)
    if data.get("openWorldOnly") and data.get("playMode") == "WORLD_STORY":
        return result
    spec = series["seasons"].get(season)
    require(spec and spec["episodes"] and "developerStoryCheckpoint" not in data,
            "WORLD_SERIES_LOCKED", "스토리 완료 기록을 확인하세요.", 403)
    saved = data.get("garamPlayback") or {}
    completed = set(saved.get("completedScenes", []))
    story = data.get("storyPrologue")
    if isinstance(story, dict) and story.get("storyId") == spec["storyId"] and not story.get("developerStoryReview") and (
        "developerRehearsalSource" not in story and story.get("completionScope") == dict(playerId=player["id"], seasonId=season)):
        completed.update(story.get("completedScenes", []))
    total = spec["sceneCount"]
    required = [f"{spec['storyId']}-SC{i:04}" for i in range(1, total+1)]
    require(set(required) <= completed, "WORLD_SERIES_LOCKED", "현재 스토리를 모두 완료하세요.", 403)
    result["progress"] = dict(number=spec["number"], storyId=spec["storyId"], completed=total, total=total,
                              percent=100, endingReached=(saved.get("sceneId") == required[-1] or
                              bool(story and story.get("stage") == "COMPLETE" and story.get("sceneId") == required[-1])))
    return result


def allowed(player):
    data = player["data"]
    require(data.get("openWorldOnly") is True and data.get("playMode") == "WORLD_STORY"
            and policy()[0]["serviceStatus"] == "OPEN",
            "INVALID_STATE", "코스튬은 오픈월드 전용 캐릭터만 이용할 수 있습니다.", 403)


def public(spec):
    return {k: v for k, v in spec.items() if k != "valueP"}


def receive(db, player, parcel, key, now):
    allowed(player)
    spec = policy()[1]["costumes"].get(key)
    require(spec, "NOT_FOUND", "의상을 확인하세요.", 404)
    record = dict(source="parcel", parcelId=parcel, acquiredAt=now, definitionSnapshot=spec)
    inserted = db.execute("""INSERT INTO game.account_costumes(owner_id,costume_id,acquisition)
        VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING costume_id""",
        (account_owner(db, player["id"]), key, Jsonb(record))).fetchone()
    require(inserted, "INVALID_STATE", "이미 보유한 의상입니다.")


def equip(db, player, key):
    allowed(player)
    data = player["data"]
    require(data["mode"] in ("FIELD", "LOBBY"), "INVALID_STATE", "전투를 종료하세요.")
    rules = policy()[1]
    spec = rules["costumes"].get(key)
    require(spec, "NOT_FOUND", "등록된 의상을 선택하세요.", 404)
    if key != rules["defaultCostumeId"]:
        row = db.execute("SELECT acquisition FROM game.account_costumes WHERE owner_id=%s AND costume_id=%s",
                         (account_owner(db, player["id"]), key)).fetchone()
        require(row, "COSTUME_NOT_OWNED", "보유한 의상만 착용할 수 있습니다.")
        spec = row["acquisition"]["definitionSnapshot"]
    require((spec["designId"], spec["designVersion"]) == ("default", 1),
            "COSTUME_UNSUPPORTED", "지원되지 않는 의상 디자인입니다.")
    data["costumeAppearance"] = dict(costumeId=key, costumeVersion=spec["version"],
                                      designId=spec["designId"], designVersion=spec["designVersion"])


@router.get("/v2/players/me/world-series/access")
def world_access(token=Depends(access_token)):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        return access(player)


def listing(token, version):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        allowed(player)
        rules = policy()[1]
        return dict(version=version, defaultCostumeId=rules["defaultCostumeId"],
                    entries=[dict(costumeId=k, **public(v)) for k, v in rules["costumes"].items()])


@router.get("/v1/costumes")
def costumes(token=Depends(access_token)):
    return listing(token, 1)


@router.get("/v2/costumes")
def costumes_v2(token=Depends(access_token)):
    return listing(token, 2)


@router.get("/v2/players/me/costumes")
def owned(token=Depends(access_token)):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        allowed(player)
        rows = db.execute("""SELECT costume_id,acquisition FROM game.account_costumes
            WHERE owner_id=%s ORDER BY costume_id""", (account_owner(db, player["id"]),))
        return dict(playerVersion=player["data"]["version"], defaultCostumeId=policy()[1]["defaultCostumeId"],
                    entries=[dict(costumeId=r["costume_id"], source=r["acquisition"]["source"],
                                  acquiredAt=r["acquisition"]["acquiredAt"],
                                  **public(r["acquisition"]["definitionSnapshot"])) for r in rows
                             if r["costume_id"] in policy()[1]["costumes"]])
