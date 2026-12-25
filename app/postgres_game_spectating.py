"""같은 채널의 개인 전투 관전. 관전자에게는 공개 위치와 외형만 전달한다."""

import hashlib
from uuid import UUID

from fastapi import APIRouter, Depends
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from slime_core.health_precision import read_health_hundredths

from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game_battle_view import client_field, enemy_name_fields, story_opponent_appearance
from app.postgres_game_combat import FORMAT
from app.postgres_game_movement import SIZE_RANK
from app.rule_errors import require


def matches(world, battle):
    return battle["mapId"] == world["mapDefinitionId"] and (
        battle.get("storySceneId")
        or any(
            m["state"] == "ENGAGED" and m["id"] == battle["monsterId"] and m.get("battleId") == battle["id"]
            for m in world["monsters"]
        )
    )


def public_actions(actions):
    visible = []
    for action in actions[-50:]:
        entry = {key: action[key] for key in ("actorIndex", "turnId", "action") if key in action}
        if "presentation" in action:
            presentation = action["presentation"]
            entry["presentation"] = {
                key: presentation[key]
                for key in ("sequence", "actorIndex", "targetIndex", "motion", "hitTimes", "outcomes")
                if key in presentation
            }
        visible.append(entry)
    return visible


def public_result(record):
    return dict(
        id=record["id"],
        result=record["result"],
        finalActions=[a for a in public_actions(record.get("finalActions", [])) if "presentation" in a],
    )


def public_view(battle, name, viewer):
    from app.story_companions import display_fields, projected_battle
    battle = projected_battle(battle)
    skills = viewer.get("skills")
    lore = skills.get("monster_lore") if isinstance(skills, dict) else None
    units = []
    for unit in battle["units"]:
        ally = unit["side"] == "ally"
        display = dict(
            side=unit["side"],
            position=unit["position"],
            name=unit.get("name",name) if ally else unit.get("name") or unit.get("appearance", "적"),
        )
        if ally and unit.get("storyCompanion"):
            display.update(display_fields(unit))
        if not ally:
            human = unit.get("storyOpponent") or unit.get("appearance") == "human"
            if unit.get("storyOpponent"):
                display.update(story_opponent_appearance(unit))
            elif unit.get("appearance"):
                display["monsterTypeId"] = unit.get("monsterTypeId") or unit["appearance"]
                if unit.get("sizeClass") in SIZE_RANK:
                    display["sizeClass"] = unit["sizeClass"]
                display["appearance"] = "human" if human else unit["appearance"]
            display.update(enemy_name_fields(unit))
            maximum = unit.get("maxHp")
            if not human and type(lore) is int and lore > 0 and type(maximum) is int and maximum > 0:
                hp = read_health_hundredths(unit)
                display["healthBand"] = "DEFEATED" if hp == 0 else "LOW" if hp <= maximum * 50 else "HIGH"
        units.append(display)
    board = client_field(battle["battlefield"])
    return dict(
        id=battle["id"],
        round=battle["turnId"],
        currentActor=units[battle.get("actorIndex",0)]["name"],
        currentActorIndex=battle.get("actorIndex",0),
        units=units,
        actionCount=battle.get("actionCount", 0),
        actions=[
            dict(a, actor=units[a["actorIndex"]]["name"])
            for a in public_actions(battle.get("spectatorActions", []))
        ],
        field={k: board[k] for k in ("columns", "rows", "cells", "elevations") if k in board},
    )


def spectator_state(db, player, world, visible, me):
    data = player["data"]
    watching = data.get("spectatedBattleId") if data.get("mode") == "FIELD" else None
    saved = data.get("spectatorResult")
    if (
        not watching
        and data.get("mode") == "FIELD"
        and isinstance(saved, dict)
        and saved.get("id")
        and saved.get("result")
    ):
        me["spectatorResult"] = public_result(saved)
    own = data.get("battleId") if data.get("mode") == "IN_BATTLE" else None
    result = dict(storyBattles=[], spectating=None, spectatorChatRevision=None)
    for monster in visible:
        monster.pop("spectatableBattleId", None)
    rows = db.execute(
        """SELECT b.id,p.data->>'name' AS name,
        b.data->'spectatorMessages'->-1->>'id' AS revision,
        CASE WHEN b.id=%s THEN b.data - 'spectatorMessages' - 'messages'
             ELSE jsonb_build_object('id',b.id,'channel',b.channel,'mapId',b.data->'mapId',
                    'monsterId',b.data->'monsterId','status',b.data->'status',
                    'participants',b.data->'participants','storySceneId',b.data->'storySceneId')
        END AS data
        FROM game.battles b JOIN game.players p ON p.id=b.data->'participants'->>0
        WHERE b.channel=%s AND b.data->>'format'=%s AND (b.data->>'status'='ACTIVE' OR b.id=%s)
        ORDER BY b.id""",
        (watching, player["channel"], FORMAT, watching),
    ).fetchall()
    for row in rows:
        b = row["data"]
        if b["id"] != row["id"] or b["channel"] != player["channel"]:
            continue
        if b["status"] == "FINISHED" and watching == b["id"]:
            me["spectatorResult"] = public_result(
                dict(
                    id=b["id"],
                    result=b["result"],
                    finalActions=b.get("spectatorActions", []),
                )
            )
            continue
        if b["status"] != "ACTIVE" or not matches(world, b):
            continue
        name = row["name"] or "여행자"
        if data.get("mode") == "FIELD" and player["id"] not in b["participants"]:
            if b.get("storySceneId"):
                result["storyBattles"].append(dict(battleId=b["id"], monsterId=b["monsterId"], name=name))
            else:
                for monster in visible:
                    if monster["id"] == b["monsterId"]:
                        monster["spectatableBattleId"] = b["id"]
            if watching == b["id"]:
                result["spectating"] = public_view(b, name, data)
        if (own == b["id"] and player["id"] in b["participants"]) or (
            watching == b["id"] and result["spectating"]
        ):
            result["spectatorChatRevision"] = row["revision"]
    return result


def active_room(db, player, bid, write=False):
    row = db.execute(
        "SELECT data FROM game.battles WHERE id=%s AND channel=%s" + (" FOR UPDATE" if write else ""),
        (bid, player["channel"]),
    ).fetchone()
    b = row and row["data"]
    require(
        b
        and b.get("format") == FORMAT
        and b["status"] == "ACTIVE"
        and b["id"] == bid
        and b["channel"] == player["channel"],
        "SPECTATING_UNAVAILABLE",
        "현재 진행 중인 전투를 선택하세요.",
    )
    return b


def room_messages(db, player, bid, write):
    data = player["data"]
    require(
        (data.get("mode") == "FIELD" and data.get("spectatedBattleId") == bid)
        or (data.get("mode") == "IN_BATTLE" and data.get("battleId") == bid),
        "SPECTATOR_ROOM_REQUIRED",
        "참가 중이거나 관전 중인 전투에서 대화하세요.",
        403,
    )
    b = active_room(db, player, bid, write)
    require(
        (player["id"] in b["participants"]) == (data["mode"] == "IN_BATTLE"),
        "SPECTATOR_ROOM_REQUIRED",
        "참가 상태를 확인하세요.",
        403,
    )
    return b.get("spectatorMessages", [])


class Room(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    expectedVersion: int = Field(strict=True, ge=0)
    battleId: UUID


class Watch(Room):
    monsterId: str = Field(min_length=1, max_length=80)


def change(token, body):
    from app.postgres_game_players import lock_roster, snapshot

    bid = str(body.battleId)
    key = str(body.requestId)
    fingerprint = hashlib.sha256(("spectate:" + body.model_dump_json()).encode()).hexdigest()
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        pid = player["id"]
        data = player["data"]
        require(not player["active"] and data.get("mode") == "FIELD", "INVALID_STATE", "필드에서 관전하세요.")
        prior = db.execute(
            "SELECT hash FROM game.commands WHERE player=%s AND request_id=%s", (pid, key)
        ).fetchone()
        if prior:
            require(prior["hash"] == fingerprint, "REQUEST_CONFLICT", "이미 사용한 요청입니다.")
        else:
            require(data["version"] == body.expectedVersion, "VERSION_CONFLICT", "상태를 갱신하세요.")
            if isinstance(body, Watch):
                row = db.execute(
                    "SELECT data FROM game.channels WHERE id=%s FOR SHARE", (player["channel"],)
                ).fetchone()
                b = active_room(db, player, bid, True)
                require(
                    row
                    and row["data"]["status"] == "OPEN"
                    and pid not in b["participants"]
                    and body.monsterId == b["monsterId"]
                    and matches(row["data"], b),
                    "SPECTATING_UNAVAILABLE",
                    "현재 진행 중인 전투를 선택하세요.",
                )
                data["spectatedBattleId"] = bid
            else:
                require(
                    data.get("spectatedBattleId") == bid
                    or (data.get("spectatorResult") or {}).get("id") == bid,
                    "SPECTATING_UNAVAILABLE",
                    "관전 상태를 확인하세요.",
                )
                data.pop("spectatedBattleId", None)
            data.pop("spectatorResult", None)
            data["version"] += 1
            player["head"] += 1
            db.execute("UPDATE game.players SET data=%s,head=head+1 WHERE id=%s", (Jsonb(data), pid))
            db.execute(
                "INSERT INTO game.commands(player,request_id,hash,result,created) VALUES (%s,%s,%s,%s,%s)",
                (pid, key, fingerprint, Jsonb(dict(ok=True)), database_time(db)),
            )
        return dict(ok=True, state=snapshot(db, session, player))


def routes(access_token):
    router = APIRouter(prefix="/v1/game/spectating")

    @router.post("/join")
    def join(body: Watch, token=Depends(access_token)):
        return change(token, body)

    @router.post("/leave")
    def leave(body: Room, token=Depends(access_token)):
        return change(token, body)

    return router
