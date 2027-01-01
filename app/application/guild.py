"""길드 등록과 대여 후보·계약 관리. 연결과 커밋은 호출자가 관리한다."""

from uuid import uuid4

from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from app import rule_codes
from app.domain import world_drops
from app.domain.skill_loadout import LEARNED_ACTIONS
from app.domain.story_regions import WORLD_SOURCE
from app.application.world_access import require_current_channel, require_season_action
from app.longsword_identifiers import BATTLE_ACTION_LOADOUT
from app.account_ownership import account_owner
from app.application.party import operation, public_receipt, save_player
from app.application.player_view import snapshot
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.loan_formation import (
    NOVICE,
    LOAN_SCOPE,
    loan_scope,
    catalog,
    eligible,
    growth_status,
    selected_loans,
    source_kind,
    total_cp,
)
from app.longsword_identifiers import project_longsword_identifiers
from app.player_rest import rested
from app.rule_errors import RuleError, require
from app.domain import game_states
from app.domain.health_precision import (
    capture_health_precision,
    display_health_ceiling,
    read_health_hundredths,
)
from app.domain.player_precision import (
    capture_attribute_precision,
    read_attribute_hundredths,
)
from app.domain.vitality import maximum_health, starting_health

PAGE = 30
PLAYER_IDENTIFIER = r"[a-z0-9]{1,40}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
PLAYER_PATTERN = f"^({PLAYER_IDENTIFIER})$"
CURSOR_PATTERN = f"^({PLAYER_IDENTIFIER})?$"
CANDIDATE_PATTERN = f"^({PLAYER_IDENTIFIER}|{NOVICE})$"


def city_for(db, fields, player, facility, now, register=False, withdraw=False):
    city = catalog()[2].get(facility)
    code = "GUILD_REGISTRATION_REJECTED" if register else "GUILD_CANDIDATE_ACCESS_REQUIRED"
    require(city and not player["active"], code, "길드와 접속 상태를 확인하세요.")
    if withdraw:
        return city
    require_current_channel(player)
    data = player["data"]
    row = db.execute(
        """SELECT d.map_definition_id FROM game.channel_directory d
        JOIN game.channels c ON c.id=d.channel_id WHERE c.id=%s AND c.data->>'status'='OPEN'
        AND c.data->>'mapDefinitionId'=d.map_definition_id""",
        (player["channel"],),
    ).fetchone()
    field = fields.get(city, {})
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
        and data.get("mode") == game_states.PLAYER_FIELD
        and not data.get("battleId"),
        code,
        "유효한 현지 시민권을 가지고 길드 출입구에서 이용하세요.",
    )
    return city


def create_contract(db, p, body, city, source, now, fields):
    policy, npc, _, initial = catalog()
    sid = body.playerId
    if sid == NOVICE:
        owner = None
        days = npc["contractDays"]
        data = dict(
            name=npc["name"],
            hp=starting_health(npc["body"]),
            attributes={k: npc[k] for k in ("body", "intellect", "spirit")},
            skills=initial,
        )
        cp = npc["totalCP"]
    else:
        owner = sid
        bound = db.execute("""SELECT 1 FROM game.equipment_instances e
            JOIN game.world_equipment_transfers t ON e.id=t.instance_id
            WHERE e.owner_player_id=%s AND e.equipped_slot IS NOT NULL LIMIT 1""", (sid,)).fetchone()
        require(not bound, rule_codes.PARTY_CANDIDATE_UNAVAILABLE, "승계 장비를 해제해야 대여할 수 있습니다.")
        days = policy["loanDurationDays"]
        count = db.execute(
            """SELECT count(*) AS used FROM game.player_loans WHERE source_player_id=%s AND expires_at>%s
            AND coalesce(snapshot->'loanScope','{}'::jsonb)=%s""",
            (sid, now, Jsonb(loan_scope(p["data"]))),
        ).fetchone()
        require(
            count["used"] < policy["maximumBorrowers"],
            rule_codes.PARTY_CANDIDATE_UNAVAILABLE,
            "대여 정원이 찼습니다.",
        )
        data = rested(source["data"], source, now, fields)
        cp = total_cp(data)
    require(
        eligible(total_cp(p["data"]), cp),
        rule_codes.PARTY_CP_OUT_OF_RANGE,
        "대여 후보의 누적 CP를 확인하세요.",
    )
    require(
        data.get("name")
        and data.get("attributes", {}).get("body")
        and type(data.get("hp")) is int
        and isinstance(data.get("skills", {}), dict)
        and all(type(v) is int and v >= 0 for v in data.get("skills", {}).values()),
        rule_codes.PARTY_CANDIDATE_UNAVAILABLE,
        "후보의 성장 정보를 확인하세요.",
    )
    try:
        hp = read_health_hundredths(data)
        precision = {**capture_health_precision(data), **capture_attribute_precision(data)}
    except ValueError:
        raise RuleError(rule_codes.INVALID_STATE, "후보의 체력 및 능력치 기록을 확인하세요.") from None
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
        LEARNED_ACTIONS,
        world_drops.LOCKS,
        "appearanceGroups",
        "costumeAppearance",
        WORLD_SOURCE,
        BATTLE_ACTION_LOADOUT,
        "automaticPattern",
        "feedingAnatomy",
    ):
        if key in data:
            snap[key] = data[key]
    snap[LOAN_SCOPE] = loan_scope(p["data"])
    if sid == NOVICE:
        snap["guildSource"] = dict(candidateId=sid, definitionVersion=npc["version"], guildId=city)
    health = dict(
        hp=data["hp"],
        attributes=data["attributes"],
        healthRecoveryPending=not hp or bool(data.get("healthRecoveryPending")),
        version=0,
        mode=game_states.PLAYER_FIELD,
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
        rule_codes.PARTY_CANDIDATE_UNAVAILABLE,
        "본인 캐릭터는 대여할 수 없습니다.",
    )
    try:
        row = db.execute(
            "SELECT data,seen FROM game.players WHERE id=%s FOR UPDATE NOWAIT", (source_id,)
        ).fetchone()
    except LockNotAvailable:
        raise RuleError(rule_codes.STATE_CHANGED, "후보 상태가 변경 중입니다. 다시 시도하세요.") from None
    require(row and loan_scope(row["data"]) == loan_scope(p["data"]),
            rule_codes.PARTY_CANDIDATE_UNAVAILABLE, "현재 월드에서 대여할 수 있는 후보를 확인하세요.")
    return row


def registrations(db, token):
    _, p, _ = lock_roster(db, token)
    rows = db.execute(
        """SELECT city_id AS "cityId",registered_at AS "registeredAt"
        FROM game.guild_recruitments WHERE owner_player_id=%s ORDER BY city_id""",
        (p["id"],),
    ).fetchall()
    return dict(playerVersion=p["data"]["version"], entries=rows)


def register(db, facility, body, fields, token):
    _, p, _ = lock_roster(db, token)
    now = database_time(db)
    require_season_action(p, now)
    city = city_for(db, fields, p, facility, now, register=True, withdraw=not body.registered)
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
        require(
            body.expectedVersion == p["data"]["version"], rule_codes.STATE_CHANGED, "모집 상태를 갱신하세요."
        )
        p["data"]["lastUserActivityAt"] = now
        save_player(db, p)
    return dict(cityId=city, registered=body.registered, playerVersion=p["data"]["version"])


def candidates(db, facility, fields, after, token):
    _, p, _ = lock_roster(db, token)
    now = database_time(db)
    city = city_for(db, fields, p, facility, now)
    policy, npc, _, _ = catalog()
    cp = total_cp(p["data"])
    scope = loan_scope(p["data"])
    # 기존 계약은 계약 시점의 편성을 유지한다. 신규 후보만 페이지를 자르기 전에 걸러낸다.
    rows = db.execute(
        """WITH recruits AS (
        SELECT p.id,p.data->>'name' AS name,p.data->'cpLedger' AS "cpLedger",
        p.data->'seasonTransitions' AS "seasonTransitions",
        (SELECT count(*) FROM game.player_loans l WHERE l.source_player_id=p.id AND l.expires_at>%s
         AND coalesce(l.snapshot->'loanScope','{}'::jsonb)=%s) AS used,
        EXISTS(SELECT FROM game.player_loans l WHERE l.source_player_id=p.id AND l.borrower_account_id=%s AND l.expires_at>%s
         AND coalesce(l.snapshot->'loanScope','{}'::jsonb)=%s) AS borrowed
        FROM game.guild_recruitments g JOIN game.players p ON g.owner_player_id=p.id
        WHERE g.city_id=%s AND p.id<>%s AND p.id>%s AND p.id COLLATE "C" ~ %s
        AND coalesce(p.data->'openWorldOnly','false'::jsonb)=%s
        AND p.data @> %s AND NOT (p.data ? 'storyRegionReview')
        AND NOT EXISTS (SELECT FROM game.story_characters sc WHERE sc.player_id=p.id AND sc.owner_id=%s)
        AND p.id<>%s)
        SELECT * FROM recruits r
        WHERE r.borrowed OR NOT EXISTS (
            SELECT 1 FROM game.equipment_instances e
            JOIN game.world_equipment_transfers t ON e.id=t.instance_id
            WHERE e.owner_player_id=r.id AND e.equipped_slot IS NOT NULL
        )
        ORDER BY r.id LIMIT %s""",
        (
            now,
            Jsonb(scope),
            p["id"],
            now,
            Jsonb(scope),
            city,
            p["id"],
            after,
            PLAYER_PATTERN,
            Jsonb(bool(scope)),
            Jsonb(dict(scope, playMode=game_states.WORLD_STORY) if scope else {}),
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
            AND borrower_account_id=%s AND expires_at>%s
            AND coalesce(snapshot->'loanScope','{}'::jsonb)=%s""",
            (NOVICE, p["id"], now, Jsonb(scope)),
        ).fetchone()
        ok = (
            growth_status(cp, current) == game_states.LOAN_ELIGIBLE
            if current
            else eligible(cp, npc["totalCP"])
        )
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


def add(db, facility, body, fields, token, payload):
    session, p, _ = lock_roster(db, token)
    pid = p["id"]
    data = p["data"]
    require(not p["active"], rule_codes.INVALID_STATE, "기존 세션을 종료하세요.")
    prior = operation(db, pid, body.requestId)
    if prior:
        require(
            prior["request_body"] == payload,
            rule_codes.IDEMPOTENCY_CONFLICT,
            "같은 요청 ID의 편성 내용이 다릅니다.",
        )
        return dict(receipt=public_receipt(prior["receipt"]), state=snapshot(db, session, p))
    require(data["version"] == body.expectedVersion, rule_codes.STATE_CHANGED, "파티 상태를 갱신하세요.")
    require(not data.get("partyId"), rule_codes.INVALID_STATE, "기존 파티에서 나온 뒤 편성하세요.")
    now = database_time(db)
    city = city_for(db, fields, p, facility, now)
    src = lock_candidate(db, p, body.playerId)
    now = database_time(db)
    require_season_action(p, now)
    if src is not None:
        require(
            db.execute(
                "SELECT 1 FROM game.guild_recruitments WHERE city_id=%s AND owner_player_id=%s",
                (city, body.playerId),
            ).fetchone(),
            rule_codes.PARTY_CANDIDATE_UNAVAILABLE,
            "현재 길드 등록을 확인하세요.",
        )
    ids = [r["id"] for r in selected_loans(db, p) if r["expires_at"] > now]
    require(
        len(ids) < catalog()[0]["maximumPartyMembers"] - 1,
        rule_codes.PARTY_CAPACITY_FULL,
        "남은 파티 정원이 없습니다.",
    )
    rows = db.execute(
        """SELECT * FROM game.player_loans WHERE borrower_account_id=%s AND source_player_id=%s AND expires_at>%s
        AND coalesce(snapshot->'loanScope','{}'::jsonb)=%s""",
        (pid, body.playerId, now, Jsonb(loan_scope(data))),
    ).fetchall()
    require(len(rows) <= 1, rule_codes.INVALID_STATE, "활성 대여가 중복되었습니다.")
    if not rows:
        require(
            not db.execute(
                "SELECT 1 FROM game.player_loans WHERE borrower_account_id=%s AND request_id=%s",
                (pid, str(body.requestId)),
            ).fetchone(),
            rule_codes.IDEMPOTENCY_CONFLICT,
            "이미 사용한 대여 요청입니다.",
        )
    loan = rows[0] if rows else create_contract(db, p, body, city, src, now, fields)
    source_kind(loan)
    require(loan["id"] not in ids, rule_codes.PARTY_CANDIDATE_UNAVAILABLE, "이미 편성된 후보입니다.")
    require(
        loan["health_state"] and loan["health_state"].get("battleId") is None,
        rule_codes.INVALID_STATE,
        "대여 전투 상태를 확인하세요.",
    )
    require(
        growth_status(total_cp(data), loan) == game_states.LOAN_ELIGIBLE,
        rule_codes.PARTY_CP_OUT_OF_RANGE,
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


def loans(db, fields, after, token):
    _, p, _ = lock_roster(db, token)
    require_current_channel(p)
    now = database_time(db)
    cp = total_cp(p["data"])
    selected = [record["id"] for record in selected_loans(db, p)]
    rows = db.execute(
        """SELECT l.*,b.data->'units' AS units FROM game.player_loans l
        LEFT JOIN game.battles b ON b.id=l.health_state->>'battleId'
        WHERE l.borrower_account_id=%s AND l.id>%s
        AND coalesce(l.snapshot->'loanScope','{}'::jsonb)=%s AND
        (l.expires_at>%s OR l.health_state->>'battleId' IS NOT NULL OR l.id=ANY(%s))
        ORDER BY l.id LIMIT 51""",
        (p["id"], str(after) if after else "", Jsonb(loan_scope(p["data"])), now, selected),
    ).fetchall()
    entries = []
    for r in rows[:50]:
        snap = r["snapshot"]
        health = r["health_state"]
        require(health, rule_codes.INVALID_STATE, "대여 체력 정보가 필요합니다.")
        maximum = maximum_health(read_attribute_hundredths(health, "body"))
        battle = health.get("battleId") is not None
        if battle:
            health = next(
                (
                    unit
                    for unit in r["units"] or []
                    if unit.get("side") == game_states.ALLY_SIDE and unit.get("owner") == game_states.LOAN_UNIT_PREFIX + r["id"]
                ),
                None,
            )
            require(health, rule_codes.INVALID_STATE, "대여 전투 정보를 확인하세요.")
        else:
            health = rested(health, p, min(now, r["expires_at"]), fields)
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
