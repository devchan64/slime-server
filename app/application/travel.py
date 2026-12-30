"""채널 이동·통행증 발급·스토리 전이를 같은 영수증 경계에서 처리한다."""
from app import world_fields, story_escort
from slime_engine.geometry import point

from app import story_fields
from app.domain import world_channels
from app.application import world_navigation
from app.domain import story_regions
from app.domain import achievement_codes
from hashlib import sha256 as digest256
from uuid import uuid4

from app import postgres_game_story as story
from app import rule_codes, world_commands, field_story, saenyeok_story, trace_story
from app.story_engine.runtime import Context, Venue
from app.application import account_field_points
from app.application.player_view import snapshot
from app.application.world_access import require_season_action, replay_state
from app.application.receipts import RESULT, previous_command
from app.application.sessions import lock_roster
from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game_documents import PERMIT_ITEM
from app.postgres_game_economy import barter, group
from app.postgres_game_inventory import debit
from app.postgres_game_maps import unlocked_destination
from app.repositories.commands import record_command
from app.repositories import season_goals
from app.repositories.players import append_state, save_travel
from app.rule_errors import require
from app.waypoints import waypoint_arrival
from app.domain import game_states
from app.domain.player import advance_player, enter_channel
from app.domain.rewards import COINS, pay_cost


def source(db, player, maps):
    data = player["data"]
    require(
        not player["active"]
        and data.get("mode") == game_states.PLAYER_FIELD
        and not data.get("battleId")
        and not data.get("healthRecoveryPending")
        and not data.get("fieldRestStartedAt"),
        rule_codes.INVALID_STATE,
        "이동 가능한 필드 캐릭터가 필요합니다.",
    )
    row = db.execute(
        """SELECT map_definition_id FROM game.channel_directory WHERE channel_id=%s""", (player["channel"],)
    ).fetchone()
    require(world_channels.accepts(data, player["channel"]), rule_codes.INVALID_CONNECTION,
            "캐릭터와 출발 채널의 시즌이 다릅니다.", 403)
    field = row and maps.get(row["map_definition_id"])
    if field and story_regions.is_world_player(data):
        field = field.get(world_fields.VARIANT, field)
    require(field and field.get("view"), rule_codes.WORLD_UNAVAILABLE, "맵 설정을 확인하세요.")
    require(story_fields.belongs_to_story(data, field["name"]), rule_codes.STORY_MAP_LOCKED,
            "현재 스토리의 지역에서만 이동할 수 있습니다.", 403)
    return field


def guard_quote(field, data, guard, now):
    require(not story_regions.is_world_player(data), rule_codes.INVALID_STATE, "오픈월드에서는 통행증이 필요하지 않습니다.")
    center = next((g for g in field["view"]["guardCenters"] if g["id"] == guard), None)
    require(
        center and story_fields.belongs_to_story(data, center["cityId"]) and center["position"] == data["position"],
        rule_codes.GUARD_REQUIRED,
        "경비센터 위치를 확인하세요.",
    )
    policy = field["policy"]
    return {
        "guardCenterId": guard,
        "cityId": center["cityId"],
        "policyVersion": policy["version"],
        "priceP": policy["issuancePriceP"],
        "validitySeconds": policy["validitySeconds"],
        "serverTime": now,
        "expiresAt": now + policy["quoteSeconds"],
    }


def admitted(player, city, now, maps):
    data = player["data"]
    if story_regions.is_world_player(data):
        return True
    for r in data.get("citizenships", []):
        if r["cityId"] == city and r["playerId"] == player["id"] and r["startsAt"] <= now < r["expiresAt"]:
            return True
    issuers = {g["id"] for f in maps.values() for g in f["view"]["guardCenters"] if g["cityId"] == city}
    for r in data.get("travelerPermits", []):
        if (
            r["cityId"] == city
            and r["playerId"] == player["id"]
            and r["issuerId"] in issuers
            and r["itemId"] == PERMIT_ITEM
            and r["issuedAt"] <= now < r["expiresAt"]
            and r["expiresAt"] == r["issuedAt"] + maps[city]["policy"]["validitySeconds"]
        ):
            return True
    return False


def issue(player, field, maps, guard, body, now):
    data = player["data"]
    q = guard_quote(field, data, guard, now)
    require(
        now < body.quotedExpiresAt <= q["expiresAt"]
        and q["priceP"] == body.priceP
        and q["policyVersion"] == body.policyVersion,
        rule_codes.STATE_CHANGED,
        "발급 견적을 다시 조회하세요.",
    )
    require(
        not admitted(player, q["cityId"], now, maps),
        rule_codes.ALREADY_ADMITTED,
        "이미 유효한 입장 권한이 있습니다.",
    )
    if body.payment:
        barter(data, body.payment, q["priceP"])
        for key, count in body.payment.materials.items():
            debit(data, group(key), key, count)
        data[COINS] = pay_cost(data[COINS], body.payment.cashP)
    else:
        require(data.get("coins", 0) >= q["priceP"], rule_codes.INSUFFICIENT_COINS, "발급 비용이 부족합니다.")
        data[COINS] = pay_cost(data[COINS], q["priceP"])
    permit = {
        "instanceId": str(uuid4()),
        "itemId": PERMIT_ITEM,
        "playerId": player["id"],
        "cityId": q["cityId"],
        "issuerId": guard,
        "issuedAt": now,
        "expiresAt": now + q["validitySeconds"],
    }
    data.setdefault("travelerPermits", []).append(permit)
    rid = str(body.requestId)
    records = data.setdefault("travelerPermitPurchases", {})
    require(rid not in records, rule_codes.IDEMPOTENCY_CONFLICT, "이미 사용된 발급 요청입니다.")
    purchase = dict(
        guardCenterId=guard,
        policyVersion=body.policyVersion,
        priceP=body.priceP,
        quotedExpiresAt=body.quotedExpiresAt,
    )
    if body.payment:
        purchase["payment"] = body.payment.model_dump()
    receipt = dict(requestId=rid, permit=permit, **purchase)
    records[rid] = dict(request=purchase, receipt=receipt)
    return {"permit": permit, "receipt": receipt}


DESTINATION_CHANNEL = "destinationChannelId"


def travel_digest(kind, guard, body):
    """기본 출구의 기존 영수증은 유지하고 직접 선택한 도착 채널만 요청에 포함한다."""
    if kind == world_commands.TRANSITION and body.destinationChannelId is None:
        payload = body.model_dump_json(exclude={DESTINATION_CHANNEL})
    else:
        payload = body.model_dump_json()
    return digest256(f"{kind}:{guard}:{payload}".encode()).hexdigest()


def execute(token, maps, body, kind, guard=None):
    rid = str(body.requestId)
    digest = travel_digest(kind, guard, body)
    with connect() as db:
        session, player, roster = lock_roster(db, token)
        pid, data = player["id"], player["data"]
        prior = previous_command(db, pid, rid, digest)
        if prior:
            return replay_state(player, prior[RESULT])
        require(
            data.get("version") == body.expectedVersion, rule_codes.STALE_STATE, "플레이어 버전을 확인하세요."
        )
        if kind == world_commands.STORY and (trace_story.owns_story(data) or field_story.owns_feinn(data)):
            trace_story.require_garam_clear(session, roster)
        if kind == world_commands.STORY and saenyeok_story.owns_story(data):
            garam = next((row for row in roster if row["id"] == session["user_id"]), None)
            require(saenyeok_story.session_allowed(data,session,garam),rule_codes.STORY_LOCKED,"가람편 완료 기록을 확인하세요.",403)
            if story.ENGINE.resolve(data, Venue.LOBBY):
                require(not player["active"] and data["mode"] == game_states.PLAYER_LOBBY
                        and not data.get("partyId") and not data.get("battleId"),
                        rule_codes.PLAYER_BUSY, "진행 중인 접속을 확인하세요.")
                with account_field_points.for_command(db, player):
                    result = story.ENGINE.execute(Context(player,db),body,Venue.LOBBY,session=session,owner=garam)
                return save_story_or_travel(db,session,player,kind,result,rid,digest,database_time(db))
        maps = world_fields.for_player(maps, data)
        field = source(db, player, maps)
        if kind == world_commands.DESTINATION:
            from app.costume_policy import policy
            require(story_regions.is_world_player(data) and policy()[0]["serviceStatus"] == game_states.SERIES_OPEN,
                    rule_codes.WORLD_SERIES_PREPARING, "오픈월드 이용 상태를 확인하세요.", 403)
            target = body.mapId
            require(target is None or (target in maps and target != field["name"] and unlocked_destination(data, target)),
                    rule_codes.INVALID_CONNECTION, "이동 가능한 다른 지역을 선택하세요.")
            now = database_time(db)
            require_season_action(player, now)
            destination = world_navigation.replace(data, target, body.expectedRevision)
            return save_story_or_travel(db, session, player, kind, dict(worldDestination=destination),
                                        rid, digest, now)
        escort = kind == world_commands.STORY and story_escort.requested(data, body, story.view)
        channels = {player["channel"]: field["name"]}
        if kind == world_commands.TRANSITION:
            require(not data.get("partyId"), rule_codes.PARTY_LEAVE_REQUIRED, "파티를 먼저 탈퇴하세요.")
            gate = next((g for g in field["connections"] if g["id"] == body.connectionId), None)
            require(
                gate and data["position"] == {"column": gate["column"], "row": gate["row"]},
                rule_codes.INVALID_CONNECTION,
                "해당 웨이포인트 위에서 이동하세요.",
            )
            dest = gate["target"]
            require(
                (story_regions.is_world_player(data) or data.get("achievementSeasonId") == achievement_codes.INITIAL_SEASON
                 or data.get(story_regions.STORY_ID) == story_regions.TRACE
                 or field_story.key(data)) and unlocked_destination(data, dest)
                and not story_regions.closed_water_gate(data, field["name"], dest),
                rule_codes.STORY_MAP_LOCKED,
                "해당 시즌에서 이용할 수 없는 맵입니다.",
                403,
            )
            departure = world_navigation.current(data)
            destination_channel = world_channels.channel_for(data, dest)
            if body.destinationChannelId is not None:
                require(story_regions.is_world_player(data) and world_channels.accepts(data, body.destinationChannelId)
                        and body.destinationChannelId != player["channel"],
                        rule_codes.INVALID_CONNECTION, "같은 월드와 시즌의 도착 채널을 선택하세요.")
                destination_channel = body.destinationChannelId
            channels[destination_channel] = dest
        elif escort:
            dest = escort.destination
            require(not data.get("partyId"), rule_codes.PARTY_LEAVE_REQUIRED, "파티를 먼저 탈퇴하세요.")
            require(dest in maps and unlocked_destination(data, dest)
                    and bool(maps[dest].get("town")) == escort.town and point(escort.arrival) in maps[dest]["cells"],
                    rule_codes.STORY_MAP_LOCKED, "호송 도착 지점을 확인하세요.")
            destination_channel = world_channels.channel_for(data, dest)
            channels[destination_channel] = dest
        rows = db.execute(
            """SELECT c.id,c.data,d.map_definition_id FROM game.channels c
            JOIN game.channel_directory d ON d.channel_id=c.id WHERE c.id=ANY(%s) ORDER BY c.id FOR UPDATE OF c""",
            (list(channels),),
        ).fetchall()
        require(
            len(rows) == len(channels)
            and all(
                r["data"].get("status") == game_states.CHANNEL_OPEN
                and r["data"].get("mapDefinitionId") == r["map_definition_id"] == channels[r["id"]]
                and (not story_regions.is_world_player(data) or all(
                    r["data"].get(key) == data[key] for key in (world_channels.WORLD, world_channels.SEASON)))
                for r in rows
            ),
            rule_codes.CHANNEL_CLOSED,
            "출발 또는 도착 채널을 확인하세요.",
        )
        now = database_time(db)
        require_season_action(player, now)
        from app.postgres_game_recovery import settle, sync_town

        settle(player, maps, now)
        if kind == world_commands.TRANSITION or escort:
            account_field_points.require_field_action(db, player, now)
            from app.postgres_game_population import check_seat

            check_seat(db, destination_channel, now)
            target = maps[dest]
            if escort:
                # 호송 명령 하나만 입장 근거로 사용한다. 일반 통행증을 발급하거나 변경하지 않는다.
                with account_field_points.for_command(db, player):
                    story.act(db, player, field, body, now, maps)
                arrival = escort.arrival.copy()
                departure = None
            elif target.get("town"):
                require(
                    admitted(player, dest, now, maps),
                    rule_codes.CITY_ENTRY_PERMIT_REQUIRED,
                    "시민권 또는 여행자증명서가 필요합니다.",
                    403,
                )
            if not escort:
                arrival = waypoint_arrival(field["view"], gate, target["view"])
            data.pop("spectatorResult", None)
            data.pop("spectatedBattleId", None)
            data.update(position=arrival, lastPosition=arrival, lastMapId=dest, movedAt=now)
            data.pop("scoutingRepeatHistory", None)
            enter_channel(player, destination_channel)
            season_goals.visit(db, player, target, now)
            world_navigation.arrive(data, dest, departure)
            result = {"mapId": dest, "position": arrival}
        elif kind == world_commands.PERMIT:
            result = issue(player, field, maps, guard, body, now)
        else:
            with account_field_points.for_command(db, player):
                result = story.act(db, player, field, body, now, maps)
        sync_town(data, maps, now)
        return save_story_or_travel(db, session, player, kind, result, rid, digest, now)


def save_story_or_travel(db, session, player, kind, result, rid, digest, now):
    """플레이어·이벤트·재시도 영수증을 같은 트랜잭션에 남긴다."""
    pid, data = player["id"], player["data"]
    advance_player(player)
    save_travel(db, player)
    result["state"] = snapshot(db, session, player)
    result.update(
        ok=True,
        kind=kind,
        requestId=rid,
        version=data["version"],
        epoch=player["epoch"],
        cursor=player["head"],
    )
    record_command(db, pid, rid, digest, result, now)
    append_state(db, player, result["state"], now)
    return result
