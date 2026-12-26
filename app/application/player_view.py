"""현재 트랜잭션 안에서 조회용 사본을 조립한다. 저장 원본은 갱신하지 않는다."""

from app import rule_codes
from app.field_monster_view import project_field_monster
from app.postgres_game_battle_view import restore_result
from app.postgres_game_combat import (
    BATTLE_GUIDANCE,
    BATTLE_REVIEW,
    FORMAT,
    compatible_battle,
    public_battle,
)
from app.postgres_game_documents import citizenship_summary, permit_summary
from app.postgres_game_inventory import bag, catalog
from app.postgres_game_points import FP_MAX
from app.postgres_game_progression import SKILL_BASELINES, growth_quotes
from app.postgres_game_observation import exploration_options, scouting_options
from app.combat_stats import SKILLS
from app.player_rest import MODE
from app.postgres_game_story import view as story_view
from app.rule_errors import require
from app.domain import game_states
from app.domain.health_precision import HEALTH_POINT_FRACTION_SCALE
from app.domain.battle_stats import BODY, HP
from app.domain.player_precision import ATTRIBUTES, read_attribute_hundredths
from app.domain.vitality import player_health


def material_label(*values):
    """마지막 후보는 비어 있지 않은 재료 ID 또는 검증된 이름이다."""
    return next(value.strip() for value in values if isinstance(value, str) and value.strip())


def report_materials(entries, *, distribution=False):
    """저장한 수량과 분배 이력은 유지하고 응답 사본에만 재료명을 붙인다."""
    rows = []
    for item in entries or []:
        if not isinstance(item, dict):
            continue
        key = item.get("materialId")
        if not isinstance(key, str) or not key.strip() or "quantity" not in item:
            continue
        spec = catalog()["materials"].get(key, {})
        saved = item.get("nameTranslations")
        if not isinstance(saved, dict):
            saved = {}
        ko = material_label(spec.get("name"), saved.get("ko"), item.get("name"), saved.get("en"), key)
        en = material_label(spec.get("englishName"), saved.get("en"), ko)
        row = dict(materialId=key, quantity=item["quantity"], name=ko, nameTranslations=dict(ko=ko, en=en))
        if distribution:
            row.update(
                mineQuantity=item.get("mineQuantity", 0),
                recipients=item.get("recipients") or [],
                allocations=item.get("allocations") or [],
            )
        rows.append(row)
    return rows


def report_loot(last):
    result = dict(materials=report_materials(last.get("materials")))
    if "lostMaterials" in last:
        result["lostMaterials"] = report_materials(last["lostMaterials"])
    distribution = last.get("rewardDistribution")
    if isinstance(distribution, dict):
        result["rewardDistribution"] = dict(
            distribution, materials=report_materials(distribution.get("materials"), distribution=True)
        )
    return result


def visible_party(db, player, world, data):
    party = world.get("parties", {}).get(data.get("partyId"))
    if party and player["id"] in party["members"]:
        party = {key: party[key] for key in ("id", "leader", "members")}
    else:
        party = None
    members = []
    if party:
        rows = db.execute(
            """SELECT id,data->>'name' AS name,data->>'mode' AS mode,
                             data->'position' AS position FROM game.players
                             WHERE channel=%s AND id=ANY(%s) AND data->>'partyId'=%s
                             ORDER BY id""",
            (player["channel"], party["members"], party["id"]),
        ).fetchall()
        members = [
            row for row in rows if row["name"] and row["position"] and row["mode"] != game_states.PLAYER_LOBBY
        ]
    return party, members


def visible_battle(db, player, world, data):
    battle = None
    if data.get(MODE) == game_states.PLAYER_IN_BATTLE and data.get("battleId"):
        record = db.execute(
            "SELECT data FROM game.battles WHERE id=%s AND channel=%s", (data["battleId"], player["channel"])
        ).fetchone()
        current = record and compatible_battle(db, player, world, record["data"])
        require(
            current
            and current.get("id") == data["battleId"]
            and player["id"] in current.get("participants", []),
            BATTLE_REVIEW,
            BATTLE_GUIDANCE,
        )
        battle = public_battle(current, player["id"], data["name"])
    return battle


def last_battle_result(db, player, data):
    result = None
    last = data.get("lastResult")
    if isinstance(last, dict):
        result = {
            key: last[key]
            for key in ("battleId", "storySceneId", "finalAction", "result", "xp", "coins")
            if key in last
        }
        if (
            data.get("lastResultVersion", 1) == 1
            and isinstance(last.get("battleId"), str)
            and last["battleId"]
            and ("storySceneId" not in last or "finalAction" not in last)
        ):
            # 이전 채널에서 끝난 전투도 ID와 참가자로 검증한다. 저장 원본은 변경하지 않는다.
            finished = db.execute("SELECT data FROM game.battles WHERE id=%s", (last["battleId"],)).fetchone()
            if finished and isinstance(finished["data"], dict) and finished["data"].get("format") == FORMAT:
                restore_result(result, finished["data"], player["id"])
        result.update(report_loot(last))
    return result


def snapshot(db, session, player):
    """잠금 중인 플레이어와 같은 트랜잭션에서 채널·파티·전투를 공개 형식으로 조립한다."""
    from app.postgres_game_achievements import skill_definitions

    row = db.execute(
        """SELECT d.address,d.map_definition_id,c.data
        FROM game.channels c JOIN game.channel_directory d ON d.channel_id=c.id
        WHERE c.id=%s AND c.data->>'mapDefinitionId'=d.map_definition_id""",
        (player["channel"],),
    ).fetchone()
    require(
        row and isinstance(row["data"].get("monsters"), list) and "format" not in row["data"],
        rule_codes.WORLD_UNAVAILABLE,
        "현재 채널의 월드 초기화가 필요합니다.",
    )
    world = row["data"]
    data = player["data"]
    me = {
        key: data[key]
        for key in (
            "name",
            "mode",
            "position",
            "hp",
            "fp",
            "coins",
            "version",
            "attributes",
            SKILL_BASELINES,
            "cp",
            "sp",
            "achievementSeasonId",
            "lastMapId",
            "fieldFacing",
            "healthRecoveryPending",
            "lastPartyDisband",
            "costumeAppearance",
        )
        if key in data
    }
    from app.channel_jobs import database_time
    from app.runtime_fields import runtime_fields

    now = database_time(db)
    map_id = row["map_definition_id"]
    fields = runtime_fields()
    field = fields.get(map_id, {})
    view = dict(field.get("view", {}))
    if view:
        labels = field["worldV2"]["nameTranslations"]
        view.update(name=labels["ko"], nameTranslations=labels)
    if "fp" in data:
        me["fpMax"] = FP_MAX
    if HP in data and BODY in data.get(ATTRIBUTES, {}):
        health = player_health(data)
        me.update(maxHp=health.maximum_hp, healthDepleted=health.depleted, healthFull=health.full)
    me.update(
        lastMapId=data.get("lastMapId", map_id),
        lastPosition=data.get("lastPosition", data.get("position")),
        xp=data.get("xp", 0),
        cpGeneral=data.get("cpGeneral", data.get("cp", 0)),
        cpSeasonal=data.get("cpSeasonal", 0),
        requiresStartSpawn=data.get("requiresStartSpawn", False),
        storyScriptVersion=2,
        storyProloguePending=data.get("storyProloguePending", False),
    )
    if "personalMarkers" in data:
        me["personalMarkers"] = [
            {k: m[k] for k in ("id", "mapId", "kind", "position", "createdAt", "expiresAt")}
            for m in data["personalMarkers"]
            if m["mapId"] == player["channel"] and m["createdAt"] <= now < m["expiresAt"]
        ]
    settled = data.get("fieldRestSettledAt")
    me["fieldRest"] = dict(
        active=data.get("fieldRestStartedAt") is not None,
        automatic=bool(data.get("townRecoveryMapId")),
        startedAt=data.get("fieldRestStartedAt"),
        nextRecoveryAt=None if settled is None else settled + 60,
    )
    rest_field = fields.get(data.get("lastMapId", map_id))
    if (
        rest_field
        and rest_field.get("spawn")
        and data.get("position")
        and "body" in data.get("attributes", {})
    ):
        from app.domain.vitality import recovery_hundredths

        me["fieldRest"]["recoveryPerMinute"] = (
            recovery_hundredths(read_attribute_hundredths(data, BODY), rest_field, data["position"]) / HEALTH_POINT_FRACTION_SCALE
        )
    me.update(
        automaticPattern=data.get("automaticPattern"),
        skills=data.get("skills", {}),
        battleSkillLoadout=data.get("battleSkillLoadout", []),
        battleSkillSlotLimit=catalog()["skillIndex"]["loadoutLimit"],
    )
    if data.get(ATTRIBUTES) and SKILLS in data:
        me.update(growthQuotes=growth_quotes(data))
    if data.get(MODE) == game_states.PLAYER_FIELD and SKILLS in data:
        skills = data[SKILLS]
        me.update(exploration=exploration_options(skills), scouting=scouting_options(skills))
    definitions = skill_definitions()
    me.update(skillDefinitions={key: definitions[key] for key in me["skills"] if key in definitions})
    from app.postgres_game_economy import permit_payment_options

    permit_options = permit_payment_options(field, data)
    if permit_options is not None:
        me["travelerPayment"] = permit_options
    me["citizenshipSummary"] = citizenship_summary(player, fields, now)
    me["travelerPermitSummary"] = permit_summary(player, fields, now)
    me.update(
        id=player["id"], nickname=data["name"], bag=bag(data), storyPrologue=story_view(data, fields, db=db)
    )
    me["bag"]["unknownWeightQuantity"] += len(me["travelerPermitSummary"]["records"])
    if data.get("achievementSeasonId") == "initial":
        me["protagonistNames"] = (
            dict(ko=data["name"], en=data["name"])
            if data.get("openWorldOnly")
            else dict(ko="가람", en="Garam")
        )
        me["storyProloguePending"] = (
            me["storyProloguePending"] and me["storyPrologue"].get("sceneId") == "opening"
        )
    party, members = visible_party(db, player, world, data)
    me.update(partyId=data.get("partyId"), borrowedPartyLoanIds=data.get("borrowedPartyLoanIds", []))
    battle = visible_battle(db, player, world, data)
    result = last_battle_result(db, player, data)
    visible = (
        [project_field_monster(m, field) for m in world["monsters"] if m["state"] != game_states.MONSTER_COOLDOWN]
        if data.get(MODE) == game_states.PLAYER_FIELD
        else []
    )
    room = "battle:" + battle["id"] if battle else "map:" + player["channel"]
    location = dict(
        id=room,
        kind=game_states.BATTLE_ROOM if battle else game_states.FIELD_ROOM,
        mapId=row["map_definition_id"],
        chatRoomId=room,
        roomReady=bool(battle or data.get(MODE) == game_states.PLAYER_FIELD),
    )
    from app.spectator_view import spectator_state

    spectator = spectator_state(db, player, world, visible, me)
    reservation = next(
        (
            {k: r[k] for k in ("id", "monsterId", "members", "ready", "deadline") if k in r}
            for r in world.get("reservations", {}).values()
            if player["id"] in r["members"]
        ),
        None,
    )
    me.update(lastResult=result, battleId=battle["id"] if battle else None)
    invitations = [
        {k: i[k] for k in ("id", "from", "partyId", "expires") if k in i}
        for i in world.get("invitations", [])
        if i.get("to") == player["id"]
        and i.get("expires", 0) > now
        and i.get("partyId") in world.get("parties", {})
    ]
    return dict(
        protocolVersion=2,
        serverTime=now,
        map=view,
        messages=[],
        reservation=reservation,
        location=location,
        party=party,
        members=members,
        invitations=invitations,
        **spectator,
        generation=session["generation"],
        epoch=player["epoch"],
        cursor=player["head"],
        me=me,
        channel=dict(id=player["channel"], address=row["address"], mapDefinitionId=row["map_definition_id"]),
        channelStatus=world["status"],
        version=world["version"],
        monsters=visible,
        battle=battle,
        lastResult=result,
    )
