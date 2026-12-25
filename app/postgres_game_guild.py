"""길드 현장 모집, 대여 계약과 전투 참가 자격 조회."""

from functools import lru_cache
from uuid import UUID, uuid4

import yaml
from fastapi import APIRouter, Depends, Query, Request
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app.channel_jobs import database_time
from app.content_release import collect
from app.db import connect
from app.postgres_game_party import Command, operation, public_receipt, save_player
from app.postgres_game_players import access_token, lock_roster, snapshot
from app.rule_errors import RuleError, require
from slime_core.health_precision import read_health_hundredths, capture_health_precision
from slime_core.player_precision import capture_attribute_precision
from app.account_ownership import account_owner
from app.longsword_identifiers import project_longsword_identifiers
from app.postgres_game_world import point, distance
from slime_core.health_precision import write_health_hundredths, display_health_ceiling
from slime_core.player_precision import read_attribute_hundredths

router = APIRouter()
PAGE = 30
NOVICE = "guild:novice"


class Registration(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    registered: bool
    expectedVersion: int = Field(ge=0)


class Candidate(Command):
    playerId: str = Field(pattern=r"^(?:[a-z0-9]{1,40}|guild:novice)$")


@lru_cache(maxsize=1)
def catalog():
    files = collect()

    def read(path):
        return yaml.safe_load(files["ledger/" + path])["data"]

    policy = read("party/eligibility.yaml")
    novice = read("party/guild-novice.yaml")
    if novice["candidateId"] != NOVICE or novice["costP"] != 0 or policy["loanComparison"] != "snapshot":
        raise ValueError("길드 대여 정책을 확인하세요.")
    guilds = {}
    for path in files:
        if path.startswith("ledger/cities/facilities/") and path.endswith(".yaml"):
            entry = read(path[7:])
            if entry["kind"] == "guild":
                guilds[path.split("/")[-1][:-5]] = entry["cityId"]
    skills = read("skills/index.yaml")["includes"]["skills"]
    initial = {
        key: novice["startingSkillLevel"] for key, path in skills.items() if read("skills/" + path)["initial"]
    }
    return policy, novice, guilds, initial


def city_for(db, request, player, facility, now, register=False, withdraw=False):
    city = catalog()[2].get(facility)
    code = "GUILD_REGISTRATION_REJECTED" if register else "GUILD_CANDIDATE_ACCESS_REQUIRED"
    require(city and not player["active"], code, "길드와 접속 상태를 확인하세요.")
    if withdraw:
        return city
    data = player["data"]
    row = db.execute(
        """SELECT d.map_definition_id FROM game.channel_directory d
        JOIN game.channels c ON c.id=d.channel_id WHERE c.id=%s AND c.data->>'status'='OPEN'
        AND c.data->>'mapDefinitionId'=d.map_definition_id""",
        (player["channel"],),
    ).fetchone()
    field = request.app.state.fields.get(city, {})
    entrance = next(
        (b["entrance"] for b in field.get("facilities", []) if b.get("facilityId") == facility), None
    )
    citizen = any(
        r.get("cityId") == city
        and r.get("playerId") == player["id"]
        and r.get("source") in ("initial", "purchase")
        and type(r.get("startsAt")) in (float, int)
        and type(r.get("expiresAt")) in (float, int)
        and 0 <= r["startsAt"] <= now < r["expiresAt"]
        for r in data.get("citizenships", [])
        if isinstance(r, dict)
    )
    require(
        row
        and row["map_definition_id"] == city
        and entrance
        and data.get("position") == entrance
        and citizen
        and data.get("mode") == "FIELD"
        and not data.get("battleId"),
        code,
        "유효한 현지 시민권을 가지고 길드 출입구에서 이용하세요.",
    )
    return city


@router.get("/v1/game/guild-recruitments")
def registrations(token=Depends(access_token)):
    with connect() as db:
        _, p, _ = lock_roster(db, token)
        rows = db.execute(
            """SELECT city_id AS "cityId",registered_at AS "registeredAt"
            FROM game.guild_recruitments WHERE owner_player_id=%s ORDER BY city_id""",
            (p["id"],),
        ).fetchall()
        return dict(playerVersion=p["data"]["version"], entries=rows)


@router.post("/v1/game/guilds/{facility}/registration")
def register(facility: str, body: Registration, request: Request, token=Depends(access_token)):
    with connect() as db:
        _, p, _ = lock_roster(db, token)
        now = database_time(db)
        city = city_for(db, request, p, facility, now, register=True, withdraw=not body.registered)
        if body.registered:
            changed = db.execute(
                """INSERT INTO game.guild_recruitments(owner_player_id,city_id,registered_at)
             VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
                (p["id"], city, now),
            ).rowcount
        else:
            changed = db.execute(
                "DELETE FROM game.guild_recruitments WHERE owner_player_id=%s AND city_id=%s", (p["id"], city)
            ).rowcount
        if changed:
            require(body.expectedVersion == p["data"]["version"], "STATE_CHANGED", "모집 상태를 갱신하세요.")
            p["data"]["lastUserActivityAt"] = now
            save_player(db, p)
        return dict(cityId=city, registered=body.registered, playerVersion=p["data"]["version"])


def total_cp(data):
    adjustment = 0
    for transition in data.get("seasonTransitions", []):
        adjustment = (
            0 if transition.get("resetPolicy") == "new_life" else adjustment + transition["adjustment"]
        )
    total = adjustment + sum(
        e["amount"] for e in data.get("cpLedger", []) if e["scope"] in ("GENERAL", "SEASONAL")
    )
    require(type(total) is int and total >= 0, "INVALID_STATE", "누적 CP 기록을 확인하세요.")
    return total


def eligible(cp, other):
    delta = catalog()[0]["toleranceBasisPoints"]
    return type(other) is int and other >= 0 and (10000 - delta) * cp <= 10000 * other <= (10000 + delta) * cp


def growth_status(cp, record):
    growth = record["snapshot"].get("partyGrowthSnapshot")
    if not isinstance(growth, dict) or growth.get("version") != 1 or type(growth.get("totalCP")) is not int:
        return "MIGRATION_REQUIRED"
    return "ELIGIBLE" if eligible(cp, growth["totalCP"]) else "OUT_OF_RANGE"


def source_kind(record):
    src = record["source_player_id"]
    guild = record["snapshot"].get("guildSource")
    if src == NOVICE:
        require(
            record["owner_account_id"] is None
            and isinstance(guild, dict)
            and guild.get("candidateId") == src
            and guild.get("guildId"),
            "INVALID_STATE",
            "길드 계약 정보를 확인하세요.",
        )
        return "GUILD"
    require(
        src and ":" not in src and src == record["owner_account_id"] and guild is None,
        "INVALID_STATE",
        "대여 소유 정보를 확인하세요.",
    )
    return "USER"


@router.get("/v1/game/guilds/{facility}/party-candidates")
@router.get("/v2/game/guilds/{facility}/party-candidates")
def candidates(
    facility: str,
    request: Request,
    after: str = Query("", max_length=40, pattern="^[a-z0-9]*$"),
    token=Depends(access_token),
):
    with connect() as db:
        _, p, _ = lock_roster(db, token)
        now = database_time(db)
        city = city_for(db, request, p, facility, now)
        policy, npc, _, _ = catalog()
        cp = total_cp(p["data"])
        rows = db.execute(
            """SELECT p.id,p.data->>'name' AS name,p.data->'cpLedger' AS "cpLedger",
            p.data->'seasonTransitions' AS "seasonTransitions",
            (SELECT count(*) FROM game.player_loans l WHERE l.source_player_id=p.id AND l.expires_at>%s) AS used,
            EXISTS(SELECT FROM game.player_loans l WHERE l.source_player_id=p.id AND l.borrower_account_id=%s AND l.expires_at>%s) AS borrowed
            FROM game.guild_recruitments g JOIN game.players p ON g.owner_player_id=p.id
            WHERE g.city_id=%s AND p.id<>%s AND p.id>%s AND p.id COLLATE "C" ~ '^[a-z0-9]{1,40}$'
            AND NOT EXISTS (SELECT FROM game.story_characters sc WHERE sc.player_id=p.id AND sc.owner_id=%s)
            AND p.id<>%s ORDER BY p.id LIMIT %s""",
            (
                now,
                p["id"],
                now,
                city,
                p["id"],
                after,
                account_owner(db, p["id"]),
                account_owner(db, p["id"]),
                PAGE + 1,
            ),
        ).fetchall()
        entries = []
        for row in rows[:PAGE]:
            ok = eligible(cp, total_cp({k: v for k, v in row.items() if v is not None}))
            left = max(0, policy["maximumBorrowers"] - row["used"])
            status = (
                "ALREADY_BORROWED"
                if row["borrowed"]
                else "CP_OUT_OF_RANGE"
                if not ok
                else "AVAILABLE"
                if left
                else "CAPACITY_FULL"
            )
            entries.append(
                dict(
                    playerId=row["id"],
                    name=row["name"],
                    source="USER",
                    status=status,
                    cpEligible=ok,
                    remainingBorrowerSlots=left,
                )
            )
        guild = []
        if not after:
            current = db.execute(
                """SELECT snapshot FROM game.player_loans WHERE source_player_id=%s
                AND borrower_account_id=%s AND expires_at>%s""",
                (NOVICE, p["id"], now),
            ).fetchone()
            ok = growth_status(cp, current) == "ELIGIBLE" if current else eligible(cp, npc["totalCP"])
            guild.append(
                dict(
                    playerId=NOVICE,
                    source="GUILD",
                    name=npc["name"],
                    nameTranslations=dict(ko=npc["name"], en=npc["englishName"]),
                    status="CP_OUT_OF_RANGE" if not ok else "ALREADY_BORROWED" if current else "AVAILABLE",
                    cpEligible=ok,
                    remainingBorrowerSlots=0 if current else 1,
                    costP=npc["costP"],
                    contractDays=npc["contractDays"],
                )
            )
        return dict(
            cityId=city,
            playerVersion=p["data"]["version"],
            serverTime=now,
            entries=entries,
            guildEntries=guild,
            nextCursor=rows[PAGE - 1]["id"] if len(rows) > PAGE else None,
        )


def selected_loans(db, p):
    ids = p["data"].get("borrowedPartyLoanIds", [])
    require(
        isinstance(ids, list)
        and all(isinstance(i, str) and i for i in ids)
        and len(set(ids)) == len(ids)
        and len(ids) < catalog()[0]["maximumPartyMembers"],
        "INVALID_STATE",
        "대여 편성을 확인하세요.",
    )
    if not ids:
        return []
    rows = db.execute(
        """SELECT * FROM game.player_loans WHERE borrower_account_id=%s AND id=ANY(%s) ORDER BY id""",
        (p["id"], ids),
    ).fetchall()
    require(len(rows) == len(ids), "INVALID_STATE", "본인 대여 기록을 확인하세요.")
    lookup = {r["id"]: r for r in rows}
    return [lookup[i] for i in ids]


@router.get("/v1/game/borrowed-party/participation")
def participation(request: Request, token=Depends(access_token)):
    with connect() as db:
        _, p, _ = lock_roster(db, token)
        now = database_time(db)
        eligible_rows, excluded = project_formation(db, p, now, request.app.state.fields)
        participants = [member for _, _, member in eligible_rows]
        return dict(serverTime=now, participants=participants, excluded=excluded)


def project_formation(db, p, now, fields):
    cp = total_cp(p["data"])
    participants, excluded = [], []
    for loan in selected_loans(db, p):
        member = dict(loanId=loan["id"], name=loan["snapshot"]["name"], sourceKind=source_kind(loan))
        health = loan["health_state"]
        if loan["expires_at"] <= now:
            reason = "EXPIRED"
        elif not health:
            reason = "MIGRATION_REQUIRED"
        elif health.get("battleId") is not None:
            reason = "IN_BATTLE"
        else:
            reason = growth_status(cp, loan)
            if reason == "ELIGIBLE":
                health = rested(health, p, min(now, loan["expires_at"]), fields)
            if reason == "ELIGIBLE" and (
                health.get("healthRecoveryPending") or not read_health_hundredths(health)
            ):
                reason = "RECOVERY_PENDING"
        if reason == "ELIGIBLE":
            participants.append((loan, health, member))
        else:
            excluded.append(dict(member, reason=reason))
    return participants, excluded


def create_contract(db, p, body, city, source, now, fields):
    policy, npc, _, initial = catalog()
    sid = body.playerId
    if sid == NOVICE:
        owner = None
        days = npc["contractDays"]
        data = dict(
            name=npc["name"],
            hp=5 + 5 * npc["body"],
            attributes={k: npc[k] for k in ("body", "intellect", "spirit")},
            skills=initial,
        )
        cp = npc["totalCP"]
    else:
        owner = sid
        days = policy["loanDurationDays"]
        count = db.execute(
            """SELECT count(*) AS used FROM game.player_loans WHERE source_player_id=%s AND expires_at>%s""",
            (sid, now),
        ).fetchone()
        require(
            count["used"] < policy["maximumBorrowers"], "PARTY_CANDIDATE_UNAVAILABLE", "대여 정원이 찼습니다."
        )
        data = rested(source["data"], source, now, fields)
        cp = total_cp(data)
    require(eligible(total_cp(p["data"]), cp), "PARTY_CP_OUT_OF_RANGE", "대여 후보의 누적 CP를 확인하세요.")
    require(
        data.get("name")
        and data.get("attributes", {}).get("body")
        and type(data.get("hp")) is int
        and isinstance(data.get("skills", {}), dict)
        and all(type(v) is int and v >= 0 for v in data.get("skills", {}).values()),
        "PARTY_CANDIDATE_UNAVAILABLE",
        "후보의 성장 정보를 확인하세요.",
    )
    try:
        hp = read_health_hundredths(data)
        precision = {**capture_health_precision(data), **capture_attribute_precision(data)}
    except ValueError:
        raise RuleError("INVALID_STATE", "후보의 체력 및 능력치 기록을 확인하세요.") from None
    equipment = data.get("equipmentLoadout", dict(version=1, slots={}))
    snap = dict(
        version=1,
        name=data["name"],
        hp=data["hp"],
        attributes=data["attributes"],
        skills=data.get("skills", {}),
        partyGrowthSnapshot=dict(version=1, totalCP=cp),
        battleSkillLoadout=data.get("battleSkillLoadout", []),
        equipmentLoadout=equipment,
        **precision,
    )
    for key in (
        "attributeGrowthBaselines",
        "skillGrowthBaselines",
        "appearanceGroups",
        "costumeAppearance",
        "automaticPattern",
        "feedingAnatomy",
    ):
        if key in data:
            snap[key] = data[key]
    if sid == NOVICE:
        snap["guildSource"] = dict(candidateId=sid, definitionVersion=npc["version"], guildId=city)
    health = dict(
        hp=data["hp"],
        attributes=data["attributes"],
        healthRecoveryPending=not hp or bool(data.get("healthRecoveryPending")),
        version=0,
        mode="FIELD",
        battleId=None,
        **precision,
    )
    return db.execute(
        """INSERT INTO game.player_loans(id,source_player_id,owner_account_id,borrower_account_id,
        request_id,snapshot,started_at,expires_at,health_state,equipment_state)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (
            str(uuid4()),
            sid,
            owner,
            p["id"],
            str(body.requestId),
            Jsonb(snap),
            now,
            now + days * 86400,
            Jsonb(health),
            Jsonb(equipment),
        ),
    ).fetchone()


def lock_candidate(db, p, source_id):
    if source_id == NOVICE:
        return None
    require(
        source_id != p["id"] and account_owner(db, source_id) != account_owner(db, p["id"]),
        "PARTY_CANDIDATE_UNAVAILABLE",
        "본인 캐릭터는 대여할 수 없습니다.",
    )
    try:
        row = db.execute(
            "SELECT data,seen FROM game.players WHERE id=%s FOR UPDATE NOWAIT", (source_id,)
        ).fetchone()
    except LockNotAvailable:
        raise RuleError("STATE_CHANGED", "후보 상태가 변경 중입니다. 다시 시도하세요.") from None
    require(row, "PARTY_CANDIDATE_UNAVAILABLE", "후보를 찾을 수 없습니다.")
    return row


@router.post("/v1/game/guilds/{facility}/party-members")
@router.post("/v2/game/guilds/{facility}/party-members")
def add(facility: str, body: Candidate, request: Request, token=Depends(access_token)):
    payload = dict(body.model_dump(mode="json"), facilityId=facility, removedLoanId=None)
    with connect() as db:
        session, p, _ = lock_roster(db, token)
        pid = p["id"]
        data = p["data"]
        require(not p["active"], "INVALID_STATE", "기존 세션을 종료하세요.")
        prior = operation(db, pid, body.requestId)
        if prior:
            require(
                prior["request_body"] == payload,
                "IDEMPOTENCY_CONFLICT",
                "같은 요청 ID의 편성 내용이 다릅니다.",
            )
            return dict(receipt=public_receipt(prior["receipt"]), state=snapshot(db, session, p))
        require(data["version"] == body.expectedVersion, "STATE_CHANGED", "파티 상태를 갱신하세요.")
        require(not data.get("partyId"), "INVALID_STATE", "기존 파티에서 나온 뒤 편성하세요.")
        now = database_time(db)
        city = city_for(db, request, p, facility, now)
        src = lock_candidate(db, p, body.playerId)
        if src is not None:
            require(
                db.execute(
                    "SELECT 1 FROM game.guild_recruitments WHERE city_id=%s AND owner_player_id=%s",
                    (city, body.playerId),
                ).fetchone(),
                "PARTY_CANDIDATE_UNAVAILABLE",
                "현재 길드 등록을 확인하세요.",
            )
        ids = [r["id"] for r in selected_loans(db, p) if r["expires_at"] > now]
        require(
            len(ids) < catalog()[0]["maximumPartyMembers"] - 1,
            "PARTY_CAPACITY_FULL",
            "남은 파티 정원이 없습니다.",
        )
        rows = db.execute(
            """SELECT * FROM game.player_loans WHERE borrower_account_id=%s AND source_player_id=%s AND expires_at>%s""",
            (pid, body.playerId, now),
        ).fetchall()
        require(len(rows) <= 1, "INVALID_STATE", "활성 대여가 중복되었습니다.")
        if not rows:
            require(
                not db.execute(
                    "SELECT 1 FROM game.player_loans WHERE borrower_account_id=%s AND request_id=%s",
                    (pid, str(body.requestId)),
                ).fetchone(),
                "IDEMPOTENCY_CONFLICT",
                "이미 사용한 대여 요청입니다.",
            )
        loan = rows[0] if rows else create_contract(db, p, body, city, src, now, request.app.state.fields)
        source_kind(loan)
        require(loan["id"] not in ids, "PARTY_CANDIDATE_UNAVAILABLE", "이미 편성된 후보입니다.")
        require(
            loan["health_state"] and loan["health_state"].get("battleId") is None,
            "INVALID_STATE",
            "대여 전투 상태를 확인하세요.",
        )
        require(
            growth_status(total_cp(data), loan) == "ELIGIBLE",
            "PARTY_CP_OUT_OF_RANGE",
            "계약 당시 누적 CP를 확인하세요.",
        )
        ids.append(loan["id"])
        data.update(borrowedPartyLoanIds=ids, lastUserActivityAt=now, communityLoanSeenAt=now)
        save_player(db, p)
        receipt = dict(
            requestId=str(body.requestId), loanId=loan["id"], action="ADD", loanIds=ids, completedAt=now
        )
        db.execute(
            """INSERT INTO game.borrowed_formation_operations(owner_player_id,request_id,request_body,receipt)
            VALUES (%s,%s,%s,%s)""",
            (pid, str(body.requestId), Jsonb(payload), Jsonb(receipt)),
        )
        return dict(receipt=receipt, state=snapshot(db, session, p))


def recovery_hundredths(body, field, position):
    spawn = field["spawn"]
    safe = distance(point(position), point(spawn["startPoint"])) <= spawn["safeRadius"]
    return body * (2 if safe else 1)


def rested(health, player, now, fields):
    """기존 휴식 기록은 마지막 활동과 접속 기한까지만 읽기용 사본에 반영한다."""
    start = health.get("fieldRestSettledAt")
    if start is None or health.get("battleId"):
        return health
    data = player["data"]
    cutoff = min(now, player["seen"] + 30, data.get("lastUserActivityAt", player["seen"]) + 300)
    minutes = max(0, int((cutoff - start) // 60))
    if not minutes:
        return health
    location = health.get("lastMapId", data.get("lastMapId"))
    position = health.get("position", data.get("position"))
    field = fields.get(location)
    require(field and position, "INVALID_STATE", "휴식 위치를 확인하세요.")
    body = read_attribute_hundredths(health, "body")
    maximum = 5 + 5 * body // 100
    result = health.copy()
    write_health_hundredths(
        result, read_health_hundredths(health) + minutes * recovery_hundredths(body, field, position), maximum
    )
    if read_health_hundredths(result) * 2 >= maximum * 100:
        result["healthRecoveryPending"] = False
    return result


@router.get("/v1/game/loans")
@router.get("/v2/players/me/loans")
def loans(request: Request, after: UUID | None = None, token=Depends(access_token)):
    with connect() as db:
        _, p, _ = lock_roster(db, token)
        now = database_time(db)
        cp = total_cp(p["data"])
        selected = [record["id"] for record in selected_loans(db, p)]
        rows = db.execute(
            """SELECT l.*,b.data->'units' AS units FROM game.player_loans l
            LEFT JOIN game.battles b ON b.id=l.health_state->>'battleId'
            WHERE l.borrower_account_id=%s AND l.id>%s AND
            (l.expires_at>%s OR l.health_state->>'battleId' IS NOT NULL OR l.id=ANY(%s))
            ORDER BY l.id LIMIT 51""",
            (p["id"], str(after) if after else "", now, selected),
        ).fetchall()
        entries = []
        for r in rows[:50]:
            snap = r["snapshot"]
            health = r["health_state"]
            require(health, "INVALID_STATE", "대여 체력 정보가 필요합니다.")
            maximum = 5 + 5 * read_attribute_hundredths(health, "body") // 100
            battle = health.get("battleId") is not None
            if battle:
                health = next(
                    (
                        unit
                        for unit in r["units"] or []
                        if unit.get("side") == "ally" and unit.get("owner") == "loan:" + r["id"]
                    ),
                    None,
                )
                require(health, "INVALID_STATE", "대여 전투 정보를 확인하세요.")
            else:
                health = rested(health, p, min(now, r["expires_at"]), request.app.state.fields)
            entries.append(
                dict(
                    id=r["id"],
                    sourceKind=source_kind(r),
                    sourcePlayerId=r["source_player_id"],
                    name=snap["name"],
                    startedAt=r["started_at"],
                    expiresAt=r["expires_at"],
                    expired=now >= r["expires_at"],
                    inBattle=battle,
                    partyCpStatus=growth_status(cp, r),
                    healthRecoveryPending=not read_health_hundredths(health)
                    or bool(health.get("healthRecoveryPending")),
                    hp=min(display_health_ceiling(health), maximum),
                    maxHp=maximum,
                    attributes=snap["attributes"],
                    skills=project_longsword_identifiers(snap["skills"], "skills"),
                )
            )
        return dict(serverTime=now, entries=entries, nextCursor=rows[49]["id"] if len(rows) > 50 else None)
