"""기존 온라인 파티 정리와 계약을 보존하는 대여 편성 해제."""

import hashlib
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game_players import access_token, lock_roster, snapshot
from app.rule_errors import RuleError, require

router = APIRouter(prefix="/v1/game")


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestId: UUID
    expectedVersion: int = Field(strict=True, ge=0)


class Party(Command):
    action: Literal["CREATE", "INVITE", "ACCEPT", "LEAVE", "KICK", "DISBAND"]
    targetId: str | None = Field(default=None, max_length=40)
    invitationId: UUID | None = None


def save_player(db, player):
    player["data"]["version"] += 1
    player["head"] += 1
    db.execute(
        "UPDATE game.players SET data=%s,head=head+1 WHERE id=%s", (Jsonb(player["data"]), player["id"])
    )


def update_party(db, player, body):
    pid = player["id"]
    channel = player["channel"]
    key = player["data"].get("partyId")
    row = db.execute("SELECT data FROM game.channels WHERE id=%s FOR UPDATE", (channel,)).fetchone()
    world = row and row["data"]
    party = world and world.get("parties", {}).get(key)
    require(
        party and party["id"] == key and pid in party["members"], "PARTY_REQUIRED", "현재 파티를 확인하세요."
    )
    members = party["members"]
    require(
        len(set(members)) == len(members) and party["leader"] in members,
        "INVALID_PARTY",
        "파티 구성을 확인하세요.",
    )
    if body.action != "LEAVE":
        require(party["leader"] == pid, "LEADER_REQUIRED", "파티장만 변경할 수 있습니다.")
    if body.action == "KICK":
        require(
            body.targetId in members and body.targetId != pid, "INVALID_TARGET", "추방할 파티원을 선택하세요."
        )
    # 다른 명령이 구성원을 잠근 상태에서 채널 잠금을 기다리는 경우 순환 대기를 피한다.
    try:
        rows = db.execute(
            """SELECT id,data,head,active FROM game.players
            WHERE channel=%s AND id=ANY(%s) ORDER BY id FOR UPDATE NOWAIT""",
            (channel, members),
        ).fetchall()
    except LockNotAvailable:
        raise RuleError("PARTY_LOCKED", "다른 파티 명령을 처리 중입니다.") from None
    require(
        len(rows) == len(members)
        and all(
            not r["active"]
            and r["data"].get("partyId") == key
            and not r["data"].get("battleId")
            and r["data"].get("mode") not in ("IN_BATTLE", "SETTLING")
            for r in rows
        ),
        "PARTY_LOCKED",
        "파티원의 채널과 전투 상태를 확인하세요.",
    )
    removed = set(members) if body.action == "DISBAND" else {body.targetId if body.action == "KICK" else pid}
    reservations = world.get("reservations", {})
    cancelled = set()
    for rid, res in list(reservations.items()):
        if removed.intersection(res["members"]):
            require(set(res["members"]) <= set(members), "PARTY_LOCKED", "예약 상태를 확인하세요.")
            cancelled.update(res["members"])
            del reservations[rid]
            for monster in world["monsters"]:
                if monster["id"] == res["monsterId"] and monster["state"] == "RESERVED":
                    monster["state"] = "AVAILABLE"
    remaining = [m for m in members if m not in removed]
    if remaining:
        party["members"] = remaining
        if party["leader"] in removed:
            party["leader"] = remaining[0]
    else:
        del world["parties"][key]
    world["invitations"] = [i for i in world.get("invitations", []) if i.get("partyId") != key]
    world["version"] += 1
    db.execute("UPDATE game.channels SET data=%s WHERE id=%s", (Jsonb(world), channel))
    for member in rows:
        if member["id"] == pid:
            member = player
        data = member["data"]
        if member["id"] in removed:
            data["partyId"] = None
        if member["id"] in cancelled and data["mode"] == "RESERVED":
            data["mode"] = "FIELD"
        save_player(db, member)


@router.post("/party/commands")
def party_command(body: Party, token=Depends(access_token)):
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        require(
            body.action in ("LEAVE", "KICK", "DISBAND"),
            "ONLINE_PARTY_UNAVAILABLE",
            "온라인 파티 생성과 초대는 지원하지 않습니다.",
        )
        require(not player["active"], "INVALID_STATE", "기존 세션을 종료하세요.")
        pid = player["id"]
        rid = str(body.requestId)
        fingerprint = hashlib.sha256(("party:" + body.model_dump_json()).encode()).hexdigest()
        prior = db.execute(
            "SELECT hash FROM game.commands WHERE player=%s AND request_id=%s", (pid, rid)
        ).fetchone()
        if prior:
            require(prior["hash"] == fingerprint, "REQUEST_CONFLICT", "이미 사용한 요청입니다.")
        else:
            require(
                player["data"]["version"] == body.expectedVersion, "VERSION_CONFLICT", "상태를 갱신하세요."
            )
            update_party(db, player, body)
            db.execute(
                "INSERT INTO game.commands(player,request_id,hash,result,created) VALUES (%s,%s,%s,%s,%s)",
                (pid, rid, fingerprint, Jsonb(dict(ok=True)), database_time(db)),
            )
        return dict(ok=True, state=snapshot(db, session, player))


def operation(db, pid, rid):
    return db.execute(
        """SELECT request_body,receipt FROM game.borrowed_formation_operations
        WHERE owner_player_id=%s AND request_id=%s""",
        (pid, str(rid)),
    ).fetchone()


def public_receipt(receipt):
    return {key: receipt[key] for key in ("requestId", "loanId", "action", "loanIds", "completedAt")}


@router.get("/borrowed-party-results/{formation_request_identifier}")
def formation_result(formation_request_identifier: UUID, token=Depends(access_token)):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        record = operation(db, player["id"], formation_request_identifier)
        require(record, "PARTY_FORMATION_NOT_FOUND", "확정된 파티 편성 기록이 없습니다.", 404)
        return public_receipt(record["receipt"])


@router.post("/borrowed-party/{borrowed_loan_identifier}/remove")
def remove(borrowed_loan_identifier: UUID, body: Command, token=Depends(access_token)):
    loan = str(borrowed_loan_identifier)
    request = dict(body.model_dump(mode="json"), facilityId=None, removedLoanId=loan)
    with connect() as db:
        session, player, _ = lock_roster(db, token)
        pid = player["id"]
        data = player["data"]
        require(not player["active"], "INVALID_STATE", "기존 세션을 종료하세요.")
        prior = operation(db, pid, body.requestId)
        if prior:
            require(
                prior["request_body"] == request,
                "IDEMPOTENCY_CONFLICT",
                "같은 요청 ID의 편성 내용이 다릅니다.",
            )
            receipt = public_receipt(prior["receipt"])
        else:
            require(
                data.get("mode") == "FIELD" and not data.get("battleId"),
                "INVALID_STATE",
                "필드에서 편성을 변경하세요.",
            )
            require(data["version"] == body.expectedVersion, "STATE_CHANGED", "파티 상태를 다시 확인하세요.")
            ids = data.get("borrowedPartyLoanIds", [])
            require(
                isinstance(ids, list)
                and all(isinstance(i, str) and i for i in ids)
                and len(set(ids)) == len(ids)
                and loan in ids,
                "PARTY_CANDIDATE_UNAVAILABLE",
                "편성된 대여 파티원이 아닙니다.",
            )
            ids.remove(loan)
            now = database_time(db)
            data["lastUserActivityAt"] = now
            save_player(db, player)
            receipt = dict(
                requestId=str(body.requestId), loanId=loan, action="REMOVE", loanIds=ids, completedAt=now
            )
            db.execute(
                """INSERT INTO game.borrowed_formation_operations(owner_player_id,request_id,request_body,receipt)
                VALUES (%s,%s,%s,%s)""",
                (pid, str(body.requestId), Jsonb(request), Jsonb(receipt)),
            )
        return dict(receipt=receipt, state=snapshot(db, session, player))
