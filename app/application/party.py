"""파티 구성 변경과 대여 편성 영수증. 잠금과 커밋은 요청 단위로 처리한다."""

from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from app import rule_codes
from app.repositories.players import save_progress
from app.rule_errors import RuleError, require
from slime_core import game_states
from slime_core.player import advance_player


def save_player(db, player):
    advance_player(player)
    save_progress(db, player["id"], player["data"])


def update_party(db, player, body):
    pid = player["id"]
    channel = player["channel"]
    key = player["data"].get("partyId")
    row = db.execute("SELECT data FROM game.channels WHERE id=%s FOR UPDATE", (channel,)).fetchone()
    world = row and row["data"]
    party = world and world.get("parties", {}).get(key)
    require(
        party and party["id"] == key and pid in party["members"],
        rule_codes.PARTY_REQUIRED,
        "현재 파티를 확인하세요.",
    )
    members = party["members"]
    require(
        len(set(members)) == len(members) and party["leader"] in members,
        rule_codes.INVALID_PARTY,
        "파티 구성을 확인하세요.",
    )
    if body.action != game_states.PARTY_LEAVE:
        require(party["leader"] == pid, rule_codes.LEADER_REQUIRED, "파티장만 변경할 수 있습니다.")
    if body.action == game_states.PARTY_KICK:
        require(
            body.targetId in members and body.targetId != pid,
            rule_codes.INVALID_TARGET,
            "추방할 파티원을 선택하세요.",
        )
    # 다른 명령이 구성원을 잠근 상태에서 채널 잠금을 기다리는 경우 순환 대기를 피한다.
    try:
        rows = db.execute(
            """SELECT id,data,head,active FROM game.players
            WHERE channel=%s AND id=ANY(%s) ORDER BY id FOR UPDATE NOWAIT""",
            (channel, members),
        ).fetchall()
    except LockNotAvailable:
        raise RuleError(rule_codes.PARTY_LOCKED, "다른 파티 명령을 처리 중입니다.") from None
    require(
        len(rows) == len(members)
        and all(
            not r["active"]
            and r["data"].get("partyId") == key
            and not r["data"].get("battleId")
            and r["data"].get("mode") not in (game_states.PLAYER_IN_BATTLE, game_states.PLAYER_SETTLING)
            for r in rows
        ),
        rule_codes.PARTY_LOCKED,
        "파티원의 채널과 전투 상태를 확인하세요.",
    )
    removed = (
        set(members)
        if body.action == game_states.PARTY_DISBAND
        else {body.targetId if body.action == game_states.PARTY_KICK else pid}
    )
    reservations = world.get("reservations", {})
    cancelled = set()
    for rid, res in list(reservations.items()):
        if removed.intersection(res["members"]):
            require(set(res["members"]) <= set(members), rule_codes.PARTY_LOCKED, "예약 상태를 확인하세요.")
            cancelled.update(res["members"])
            del reservations[rid]
            for monster in world["monsters"]:
                if monster["id"] == res["monsterId"] and monster["state"] == game_states.MONSTER_RESERVED:
                    monster["state"] = game_states.MONSTER_AVAILABLE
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
        if member["id"] in cancelled and data["mode"] == game_states.PLAYER_RESERVED:
            data["mode"] = game_states.PLAYER_FIELD
        save_player(db, member)


def operation(db, pid, rid):
    return db.execute(
        """SELECT request_body,receipt FROM game.borrowed_formation_operations
        WHERE owner_player_id=%s AND request_id=%s""",
        (pid, str(rid)),
    ).fetchone()


def public_receipt(receipt):
    return {key: receipt[key] for key in ("requestId", "loanId", "action", "loanIds", "completedAt")}
