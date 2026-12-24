"""검증한 필드에서 한 칸 이동과 몬스터 배회를 처리한다."""
from functools import lru_cache
import hashlib
import os
import random
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app import channel_jobs
from app.db import connect, worker_channel_transaction
from app.postgres_game_encounter import aggro, respawn, recover_defeated
from app.postgres_game_players import access_token, lock_roster, snapshot
from app.postgres_game_points import recover
from app.postgres_game_world import distance, load_worlds, point
from app.rule_errors import require
from slime_core.battle_facing import facing_toward

router = APIRouter()


@lru_cache(maxsize=1)
def loaded_fields():
    fields = {}
    load_worlds(fields)
    return fields


def runtime_fields():
    return loaded_fields() if os.environ.get("SLIME_MAP_ASSET_ROOT") else {}


def enumerate_bridge_cells(current_bridge_record):
    current_start_cell = current_bridge_record['start']
    current_end_cell = current_bridge_record['end']
    current_column_delta = current_end_cell['column']-current_start_cell['column']
    current_row_delta = current_end_cell['row']-current_start_cell['row']
    current_span_length = abs(current_column_delta)+abs(current_row_delta)
    current_column_step = (current_column_delta>0)-(current_column_delta<0)
    current_row_step = (current_row_delta>0)-(current_row_delta<0)
    return [dict(column=current_start_cell['column']+current_column_step*current_step_index,
                 row=current_start_cell['row']+current_row_step*current_step_index)
            for current_step_index in range(current_span_length+1)]


def find_bridge_surface(current_cell_position, current_map_definition):
    return next((current_bridge_record for current_bridge_record in current_map_definition.get('bridges', [])
                 if current_cell_position in enumerate_bridge_cells(current_bridge_record)[1:-1]), None)


def resolve_bridge_step(current_start_cell, current_end_cell, current_map_definition):
    for current_cell_position in (current_start_cell, current_end_cell):
        current_bridge_record = find_bridge_surface(current_cell_position, current_map_definition)
        if current_bridge_record:
            current_bridge_cells = enumerate_bridge_cells(current_bridge_record)
            if current_start_cell not in current_bridge_cells or current_end_cell not in current_bridge_cells:
                return False
    return True


def can_step(field, start, end):
    a, b = point(start), point(end)
    terrain = field["terrain"]
    if distance(a, b) != 1 or b not in field["cells"] or frozenset((a, b)) in field["edges"]:
        return False
    if not (0 <= a[0] < terrain["columns"] and 0 <= a[1] < terrain["rows"]):
        return False
    if not resolve_bridge_step(start, end, terrain):
        return False

    def elevation(pos):
        bridge = find_bridge_surface(pos, terrain)
        if bridge:
            return bridge["elevation"]
        return terrain["elevations"][pos["row"]][pos["column"]] if "elevations" in terrain else 0

    delta = abs(elevation(start)-elevation(end))
    version = terrain.get("terrainMovementVersion", 1)
    if version == 2:
        return delta <= 1
    return version == 1 and (not delta or any({point(r["start"]), point(r["end"])} == {a, b}
                                               for r in terrain.get("ramps", [])))


class Position(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    column: int = Field(ge=0)
    row: int = Field(ge=0)


class Move(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    expectedVersion: int = Field(ge=0, strict=True)
    position: Position


def charge(field, name, data, pos, now, request_id):
    x, y = point(pos)
    if field.get("town"):
        data["lastMovementCost"] = dict(cost=0, mapId=name, requestId=request_id, at=now,
                                        position=pos,origin=data["position"],balanceAfter=data.get("fp"))
        return
    tile = "road" if find_bridge_surface(pos, field["terrain"]) else field["codes"][field["tiles"][y][x]]
    cost = field["costs"][tile]
    require(cost, "UNREACHABLE", "통행할 수 없는 지형입니다.")
    recover(data, now)
    before = data["fp"]
    require(before >= cost["baseCost"], "INSUFFICIENT_FP", "이동 FP가 부족합니다.")
    chance = cost["extraChanceBasisPoints"]
    roll = secrets.randbelow(10000) if chance else None
    extra = cost["extraCost"] if chance and roll < chance else 0
    data["fp"] -= cost["baseCost"] + extra
    data["lastMovementCost"] = dict(cost, roll=roll, appliedExtraCost=extra, cost=before-data["fp"],
                                    balanceBefore=before, balanceAfter=data["fp"], tileId=tile, mapId=name,
                                    version=field["costVersion"], position=pos, requestId=request_id,
                                    origin=data["position"], at=now)


@router.post("/v1/game/moves")
def move(body: Move, request: Request, token=Depends(access_token)):
    rid = str(body.requestId)
    digest = hashlib.sha256(("field_move:" + body.model_dump_json()).encode()).hexdigest()
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        pid, data = player["id"], player["data"]
        old = db.execute("SELECT hash,result FROM game.commands WHERE player=%s AND request_id=%s",
                         (pid, rid)).fetchone()
        if old:
            require(old["hash"] == digest and old["result"].get("kind") == "field_move",
                    "IDEMPOTENCY_CONFLICT", "다른 명령에 사용한 요청 ID입니다.")
            return old["result"]
        require(data.get("version") == body.expectedVersion, "STALE_STATE", "최신 상태를 조회하세요.")
        require(data.get("mode") == "FIELD" and not data.get("battleId") and not data.get("fieldRestStartedAt")
                and not data.get("healthRecoveryPending") and not player["active"], "INVALID_STATE", "기존 서버 세션이 종료된 필드에서만 이동할 수 있습니다.")
        row = db.execute("""SELECT d.map_definition_id AS name,c.data FROM game.channel_directory d
            JOIN game.channels c ON c.id=d.channel_id WHERE c.id=%s AND c.data->>'status'='OPEN'
            AND c.data->>'mapDefinitionId'=d.map_definition_id FOR UPDATE OF c""", (player["channel"],)).fetchone()
        field = row and request.app.state.fields.get(row["name"])
        require(field, "WORLD_UNAVAILABLE", "필드 이동 원장이 준비되지 않았습니다.")
        now = channel_jobs.database_time(db)
        require(now-data.get("movedAt", 0) >= 0.25, "MOVE_TOO_FAST", "이동 간격이 너무 짧습니다.", 429)
        pos = body.position.model_dump()
        require(can_step(field, data["position"], pos), "UNREACHABLE", "인접한 통행 가능 셀을 선택하세요.")
        from app.postgres_game_recovery import settle, sync_town
        settle(player, request.app.state.fields, now)
        data.pop("fieldRestStartedAt", None)
        if not data.get("townRecoveryMapId"):
            data.pop("fieldRestSettledAt", None)
        sync_town(data, request.app.state.fields, now)
        charge(field, row["name"], data, pos, now, rid)
        data.update(fieldFacing=facing_toward(data["position"], pos), position=pos, lastPosition=pos,
                    movedAt=now, version=data["version"]+1)
        aggro(db, player, field, row["data"], now, request.app.state.fields)
        player["head"] += 1
        db.execute("UPDATE game.players SET data=%s,head=head+1 WHERE id=%s", (Jsonb(data), pid))
        state = snapshot(db, session, player)
        require(state["channelStatus"] == "OPEN" and state["channel"]["mapDefinitionId"] == row["name"],
                "WORLD_UNAVAILABLE", "채널 상태가 변경되었습니다.")
        result = dict(state=state, ok=True, kind="field_move", requestId=rid, version=data["version"], cursor=player["head"])
        db.execute("INSERT INTO game.commands(player,request_id,hash,result,created) VALUES (%s,%s,%s,%s,%s)",
                   (pid, rid, digest, Jsonb(result), now))
        db.execute("INSERT INTO game.events(player,epoch,seq,payload,created) VALUES (%s,%s,%s,%s,%s)",
                   (pid, player["epoch"], player["head"], Jsonb(dict(state, stream="field-1")), now))
        return result


def roam(world, field, now):
    changed = False
    occupied = {point(m["position"]) for m in world["monsters"]}
    for monster in sorted(world["monsters"], key=lambda m: m["id"]):
        movement = monster.get("movement", {})
        size = field["sizes"].get(monster["id"])
        if (not size or monster["state"] != "AVAILABLE" or movement.get("mode") != "ROAM"
                or movement["nextAt"] > now or movement["interval"] <= 0):
            continue
        if movement["nextAt"]:
            x, y = point(monster["position"])
            for offset in range(4):
                dx, dy = ((0, -1), (1, 0), (0, 1), (-1, 0))[(movement["turn"]+offset) % 4]
                pos = dict(column=x+dx, row=y+dy)
                if point(pos) not in field.get("spawn_cells",field["cells"]) or point(pos) in occupied or not can_step(field, monster["position"], pos):
                    continue
                if distance(point(pos), point(movement["origin"])) > movement["radius"]:
                    continue
                span = 2 if size in ("large", "huge") else 1
                left = min(x+dx, field["terrain"]["columns"]-span)
                top = min(y+dy, field["terrain"]["rows"]-span)
                spawn = field["spawn"]
                if any(distance((left+i, top+j), point(spawn["startPoint"])) <= spawn["safeRadius"]
                       for i in range(span) for j in range(span)):
                    continue
                occupied.discard((x, y))
                occupied.add(point(pos))
                monster.update(facing=facing_toward(monster["position"], pos), position=pos)
                break
            movement["turn"] += 1
        movement["nextAt"] = now + random.uniform(0.6, 1.4)*movement["interval"]
        changed = True
    return changed


def tick_field(session, channel, field):
    job = channel_jobs.claim(channel, worker_database_session=session)
    if not job:
        return False
    try:
        with worker_channel_transaction(session) as db:
            row = db.execute("""SELECT c.data FROM game.channels c JOIN game.channel_directory d ON d.channel_id=c.id
                WHERE c.id=%s AND c.data->>'mapDefinitionId'=d.map_definition_id AND d.map_definition_id=%s
                FOR UPDATE OF c SKIP LOCKED""", (channel, field["name"])).fetchone()
            if not row:
                channel_jobs.release(db, job)
                return False
            channel_jobs.validate(db, job)
            world = row["data"]
            changed = False
            if world.get("status") == "OPEN" and world["version"] == job.version:
                now = channel_jobs.database_time(db)
                changed = recover_defeated(db, channel, now)
                changed = respawn(world, field, now) or changed
                changed = roam(world, field, now) or changed
            if changed:
                world["version"] += 1
                db.execute("UPDATE game.channels SET data=%s WHERE id=%s", (Jsonb(world), channel))
            channel_jobs.complete(db, job)
            return changed
    except channel_jobs.LeaseLost:
        return False
