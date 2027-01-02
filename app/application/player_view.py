"""현재 트랜잭션 안에서 조회용 사본을 조립한다. 저장 원본은 갱신하지 않는다."""
from app import world_fields
from app.domain.knowledge import MIGRATION, KNOWLEDGE
from app.domain.equipment_slots import LOADOUT
from app.domain.battle_stats import EQUIPMENT
from app.domain.skill_loadout import LEARNED_ACTIONS
from app.domain.action_practice import choices as practice_choices
from app.learning_policy import NAMES, battle_choices, readable_policy

from app.domain import world_gear
from app.application import account_field_points
from app.longsword_identifiers import BATTLE_ACTION_LOADOUT
from app.domain import achievement_codes, swordplay
from app import arrival_payment, story_codes, trace_story
from app import rule_codes
from app.application.world_access import require_current_channel
from app import field_story
from app.domain import story_regions, world_channels, world_season
from app.application import world_navigation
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
from app.postgres_game_inventory import bag, catalog, summarize_bag_weight
from app.domain import field_points
from app.postgres_game_progression import SKILL_BASELINES, growth_quotes, next_skill_shortfalls, study_choices
from app.postgres_game_observation import exploration_options, scouting_options
from app.combat_stats import SKILLS
from app.player_rest import MAP_ID, MODE, PLAYER_DATA, POSITION, SETTLED_AT, STARTED_AT, TOWN_MAP_ID
from app.postgres_game_story import ENGINE, view as story_view
from app.story_engine.runtime import Context, Venue
from app.rule_errors import require
from app.domain import game_states, world_drops
from app.domain.health_precision import HEALTH_POINT_FRACTION_SCALE
from app.domain.battle_stats import BODY, HP
from app.domain.player_precision import ATTRIBUTES, read_attribute_hundredths
from app.domain.player import VERSION
from app.domain.rewards import COINS
from app.domain.vitality import PENDING, SECONDS_PER_MINUTE, SPAWN, player_health, recovery_hundredths
from app.repositories.players import PLAYER_ID
from app.postgres_game_world import RESERVATIONS

RESERVATION_PARTY_ID = "partyId"
PARTY_ID = "id"
PARTY_LEADER = "leader"
PARTY_MEMBERS = "members"
RESERVATION_ID = "id"
RESERVATION_READY = "ready"
PUBLIC_RESERVATION_FIELDS = (RESERVATION_ID, "monsterId", PARTY_MEMBERS, RESERVATION_READY, "deadline")

FIRST_AID_POLICY = "firstAid"
PUBLIC_FIRST_AID_FIELDS = (
    "version", "minimumUseLevel", "literacyRequired", "restorationHp", "consumableId", "consumedOnSuccess",
)

PUBLIC_PLAYER_FIELDS = (
    "name", MODE, POSITION, HP, "fp", COINS, VERSION, ATTRIBUTES, SKILL_BASELINES,
    "cp", "sp", "achievementSeasonId", MAP_ID, "fieldFacing", PENDING,
    "lastPartyDisband", "costumeAppearance", story_regions.WORLD_SOURCE,
)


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
        grades = item.get(world_drops.PRESERVATION_COUNTS)
        if not distribution and isinstance(grades, dict) and grades and all(
            key in world_drops.REPORT_QUALITIES and type(count) is int and count > 0
            for key, count in grades.items()
        ) and sum(grades.values()) == row["quantity"]:
            row[world_drops.PRESERVATION_COUNTS] = grades.copy()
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
                             data->'position' AS position, data->>'worldSourceStory' AS "worldSourceStory"
                             FROM game.players
                             WHERE channel=%s AND id=ANY(%s) AND data->>'partyId'=%s
                             ORDER BY id""",
            (player["channel"], party["members"], party["id"]),
        ).fetchall()
        for row in rows:
            if not row["name"] or not row["position"] or row["mode"] == game_states.PLAYER_LOBBY:
                continue
            if not row.get(story_regions.WORLD_SOURCE):
                row.pop(story_regions.WORLD_SOURCE, None)
            members.append(row)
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
        report = last.get(world_drops.REPORT)
        if (isinstance(report, dict) and result.get("result") == game_states.BATTLE_WIN
                and story_regions.is_world_player(data) and report.get(world_drops.OPERATOR) == player["id"]):
            level = report.get(world_drops.REPORT_LEVEL)
            if type(level) is int and level > 0:
                result[world_drops.REPORT] = {world_drops.OPERATOR: player["id"], world_drops.REPORT_LEVEL: level}
                if report.get(world_drops.KNIFE_BONUS) is True:
                    result[world_drops.REPORT][world_drops.KNIFE_BONUS] = True
    return result


def public_player_fields(data: dict) -> dict:
    """저장 필드가 늘어도 공개 목록에 추가하기 전에는 응답에 포함하지 않는다."""
    return {key: data[key] for key in PUBLIC_PLAYER_FIELDS if key in data}


def field_rest_preview(data: dict, fields: dict, *, current_map_id: str) -> dict:
    """정산 없이 다음 회복 시각을 표시한다. 마지막 맵을 확인할 수 없으면 회복량은 생략한다."""
    settled_at = data.get(SETTLED_AT)
    preview = dict(
        active=data.get(STARTED_AT) is not None,
        automatic=bool(data.get(TOWN_MAP_ID)),
        startedAt=data.get(STARTED_AT),
        nextRecoveryAt=None if settled_at is None else settled_at + SECONDS_PER_MINUTE,
    )
    rest_field = fields.get(data.get(MAP_ID, current_map_id))
    position = data.get(POSITION)
    if not rest_field or not rest_field.get(SPAWN) or not position or BODY not in data.get(ATTRIBUTES, {}):
        return preview

    body = read_attribute_hundredths(data, BODY)
    recovery = recovery_hundredths(body, rest_field, position) + world_gear.camp_bonus(data, rest_field)
    preview.update(recoveryPerMinute=recovery / HEALTH_POINT_FRACTION_SCALE)
    return preview


def reserved_field_room_ready(player, party, reservation):
    """파티 조우 수락 전에는 필드 방을 유지한다. 기한 후에도 본인 예약 취소는 가능하다."""
    if player[PLAYER_DATA].get(MODE) != game_states.PLAYER_RESERVED or not party or not reservation:
        return False
    if not reservation.get(RESERVATION_ID) or reservation.get(RESERVATION_PARTY_ID) != party[PARTY_ID]:
        return False
    leader = party[PARTY_LEADER]
    members = reservation.get(PARTY_MEMBERS, [])
    ready = reservation.get(RESERVATION_READY, [])
    if leader not in party[PARTY_MEMBERS] or player[PLAYER_ID] not in members or len(members) < 2:
        return False
    # 예약은 파티장이 선두이고 나머지는 기존 가입 순서다. 응답 순서는 달라질 수 있다.
    ordered_members = [leader] + [member for member in party[PARTY_MEMBERS] if member != leader]
    return (members == ordered_members and len(members) == len(set(members))
            and leader in ready and set(ready) <= set(members))


def snapshot(db, session, player):
    """잠금 중인 플레이어와 같은 트랜잭션에서 채널·파티·전투를 공개 형식으로 조립한다."""

    # 전용 모드 도입 전 계정 FP 조회용 기록은 월드 플레이 권한이 없다.
    data = player["data"]
    legacy_lobby = (data.get(story_regions.OPEN_WORLD) and game_states.PLAY_MODE not in data
                    and data.get(MODE) == game_states.PLAYER_LOBBY
                    and not player["channel"].startswith(world_channels.PREFIX))
    if not legacy_lobby:
        require_current_channel(player)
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
    me = public_player_fields(data)
    if story_regions.is_world_player(data):
        me[world_season.PUBLIC] = world_season.schedule(data)
        from app.repositories import world_seasons
        me[world_season.PUBLIC].update(world_seasons.public_number(db, data))
        if world_season.INHERITANCE in data:
            me[world_season.INHERITANCE] = data[world_season.INHERITANCE]
        if world_season.BATTLE_HOLD in data:
            me[world_season.PUBLIC]["battleHold"] = data[world_season.BATTLE_HOLD]
        me[world_navigation.DESTINATION] = world_navigation.current(data)
    from app.application.costumes import STORY_MODE, world_qualification
    if data.get("achievementSeasonId"):
        me.update(worldSeries=world_qualification(player), openWorldOnly=bool(data.get(story_regions.OPEN_WORLD)),
                  playMode=data.get(game_states.PLAY_MODE, STORY_MODE))
    from app.channel_jobs import database_time
    from app.runtime_fields import runtime_fields

    now = database_time(db)
    fields = world_fields.for_player(runtime_fields(), data)
    if story_regions.is_world_player(data):
        from app.application import tracking, world_research_uses
        from app.domain import world_guild, world_research, world_guild_benefits
        from app.domain import world_delivery, world_hunt_fields
        materials = catalog()[world_hunt_fields.MATERIALS]
        notes = world_research.notebook(data, fields=fields, materials=materials)
        world_research_uses.add_processing(notes, fields)
        delivery = world_delivery.overview(data, player["id"], now, materials)
        me[world_guild.PUBLIC] = dict(world_guild.overview(data, now), research=notes, delivery=delivery,
                                      regions=world_guild.region_notebook(data, fields),
                                      benefits=world_guild_benefits.overview(data, now, fields))
        me[tracking.PUBLIC] = list(tracking.offers(data, world, now))
    map_id = row["map_definition_id"]
    field = fields.get(map_id, {})
    view = field_story.visible_map(data, field.get("view", {}))
    if story_regions.is_world_player(data):
        from app.world_routes import with_gate_protection
        view = world_gear.movement_view(data, with_gate_protection(view, field, fields))
    if view:
        labels = field["worldV2"]["nameTranslations"]
        view.update(name=labels["ko"], nameTranslations=labels)
    me["regionReviewActive"] = story_regions.REGION_REVIEW in data
    points = account_field_points.for_view(db, player)
    if field_points.BALANCE in points:
        me.update(field_points.recovery_view(points, now))
    if HP in data and BODY in data.get(ATTRIBUTES, {}):
        health = player_health(data)
        me.update(maxHp=health.maximum_hp, healthDepleted=health.depleted, healthFull=health.full)
    me.update(
        lastMapId=data.get(MAP_ID, map_id),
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
            {k: m[k] for k in ("id", "mapId", "kind", "position", "createdAt", "expiresAt")} |
            ({world_gear.DEFINITION_ID: world_gear.MONSTER_INCENSE, "radius": world_gear.INCENSE_RADIUS}
             if m.get(world_gear.DEFINITION_ID) == world_gear.MONSTER_INCENSE else {})
            for m in data["personalMarkers"]
            if m["mapId"] == player["channel"] and m["createdAt"] <= now < m["expiresAt"]
        ]
    me.update(fieldRest=field_rest_preview(data, fields, current_map_id=map_id))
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
        me.update(exploration=exploration_options(skills), scouting=scouting_options(skills, data))
        if story_regions.is_world_player(data):
            # 응급처치 실행과 같은 원장에서 공개 항목만 복사한다. 저장 데이터에는 넣지 않는다.
            policy = catalog()[FIRST_AID_POLICY]
            me[FIRST_AID_POLICY] = {key: policy[key] for key in PUBLIC_FIRST_AID_FIELDS}
    add_learning_view(me, data, player["id"])
    from app.postgres_game_economy import permit_payment_options

    permit_options = permit_payment_options(field, data)
    if permit_options is not None:
        me["travelerPayment"] = permit_options
    me["citizenshipSummary"] = citizenship_summary(player, fields, now)
    permits = permit_summary(player, fields, now)
    me.update(
        id=player["id"],
        nickname=data["name"],
        travelerPermitSummary=permits,
        bag=summarize_bag_weight(bag(data), permits),
        storyPrologue=story_view(data, fields, db=db),
    )
    arrival_payment.project(db, player, me)
    # 접속 중에는 선택 메뉴를 열 수 없으므로 이동마다 계정 본편을 재조회하지 않는다.
    if not player.get("active"):
        from app.application.costumes import unlocks_character_stories

        owner = session.get("user_id", player["id"])
        garam = player if owner == player["id"] else db.execute(
            "SELECT id,data FROM game.players WHERE id=%s", (owner,)
        ).fetchone()
        me.update(garamClearedForStories=unlocks_character_stories(garam))
        from app import saenyeok_story
        me["feinnAvailable"] = me["garamClearedForStories"] and field_story.available(story_regions.FEINN, fields)
        if field_story.owns_feinn(data) and not me["feinnAvailable"]:
            me["storyPrologue"] = None
        if field_story.key(data) and saenyeok_story.owns_story(data):
            me["saenyeokAvailable"] = saenyeok_story.session_allowed(data,session,garam)
            if not me["saenyeokAvailable"]:
                me["storyPrologue"] = None
        elif lobby := ENGINE.resolve(data, Venue.LOBBY):
            me["saenyeokAvailable"] = ENGINE.allowed(lobby, data, session, garam)
            if me["saenyeokAvailable"]:
                me["saenyeokStory"] = ENGINE.project(Context(player, db), Venue.LOBBY, session=session, owner=garam)
        else:
            me["saenyeokAvailable"] = me["garamClearedForStories"]
        me["traceAvailable"] = me["garamClearedForStories"] and trace_story.enabled() and trace_story.TOWN in fields
    if story_regions.current_story(data) == story_regions.TRACE:
        me.update( storyProloguePending=False, protagonistNames=dict(ko="트레이스", en="Trace"))
    elif story_regions.current_story(data) == story_regions.FEINN:
        me.update(storyProloguePending=False, protagonistNames=dict(ko="페인", en="Feinn"))
    elif story_regions.current_story(data) == story_regions.SAENYEOK:
        me.update(storyProloguePending=False, protagonistNames=dict(ko="새녘", en="Saenyeok"))
    elif data.get("achievementSeasonId") == achievement_codes.INITIAL_SEASON:
        me["protagonistNames"] = (
            dict(ko=data["name"], en=data["name"])
            if data.get("openWorldOnly")
            else dict(ko="가람", en="Garam")
        )
        me["storyProloguePending"] = (
            me["storyProloguePending"] and (me["storyPrologue"] or {}).get("sceneId") == story_codes.OPENING_SCENE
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
    reservations = world.get(RESERVATIONS, {})
    active_reservation = next(
        (entry for entry in reservations.values() if player[PLAYER_ID] in entry[PARTY_MEMBERS]), None
    )
    reservation = (
        {key: active_reservation[key] for key in PUBLIC_RESERVATION_FIELDS if key in active_reservation}
        if active_reservation else None
    )
    room_ready = bool(battle or data.get(MODE) == game_states.PLAYER_FIELD)
    if not room_ready and active_reservation and reservations.get(active_reservation.get(RESERVATION_ID)) is active_reservation:
        room_ready = reserved_field_room_ready(player, party, active_reservation)
    location = dict(
        id=room,
        kind=game_states.BATTLE_ROOM if battle else game_states.FIELD_ROOM,
        mapId=row["map_definition_id"],
        chatRoomId=room,
        roomReady=room_ready,
    )
    from app.spectator_view import spectator_state

    spectator = (dict(storyBattles=[], spectating=None, spectatorChatRevision=None)
                 if legacy_lobby else spectator_state(db, player, world, visible, me))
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


def add_learning_view(me: dict, data: dict, player_id: str) -> None:
    """정책 보류 시 보유 동작은 표시하되 수업이나 이전 성장 조건은 제시하지 않는다."""
    from app.postgres_game_achievements import skill_definitions
    from app.postgres_game_tactics import available_battle_actions, inherited_slots
    from app.domain.swordplay import BODY_GUARD

    definitions = skill_definitions()
    prerequisite_names = {}
    policy = readable_policy(data)
    read_only = MIGRATION in data and policy is None
    if MIGRATION in data:
        me.update(knowledgeReadOnly=read_only, learnedActionIds=list(data[LEARNED_ACTIONS]))
    if policy:
        prerequisite_names = {
            knowledge: {locale: text["name"] for locale, text in definitions[skill]["translations"].items()}
            for skill, knowledge in policy.mapping.items() if skill in definitions
        }
        prerequisite_names.update({key: subject[NAMES] for key, subject in policy.studies.items()})
        me.update(actionLearningShortfalls={
            key: policy.lessons.shortfalls(data, key)
            for key, rule in policy.lessons.rules.items()
            if rule.knowledge in data[KNOWLEDGE] and key not in data[LEARNED_ACTIONS]
        })
        me.update(practiceChoices=practice_choices(data, policy, player_id),
                  studyChoices=study_choices(data), knowledgeNames=prerequisite_names, battleLearningChoices=battle_choices(data, player_id))
    # 슬롯 편성은 무기와 무관하다. 현재 장비 안내에만 전투의 주무기 판정을 사용한다.
    me.update(longswordEquipped=swordplay.armed({EQUIPMENT: data.get(LOADOUT) or {}}))
    available = available_battle_actions(data)
    me.update(availableBattleActionIds=[key for key in available if key != BODY_GUARD])
    inherited = inherited_slots(data, available)
    if inherited is not None:
        me.update(inheritedBattleActionIds=inherited)
    if BATTLE_ACTION_LOADOUT in data:
        me[BATTLE_ACTION_LOADOUT] = swordplay.current_slots(data[BATTLE_ACTION_LOADOUT])
    if not read_only and data.get(ATTRIBUTES) and SKILLS in data:
        # 미보유 선행 스킬도 이름만 제공한다. 습득 목록에는 추가하지 않는다.
        me.update(skillGrowthShortfalls={
            key: [
                dict(id=required, **amounts,
                     names=prerequisite_names.get(required) or (
                         {locale: text["name"] for locale, text in definitions[required]["translations"].items()}
                         if required in definitions else None))
                for required, amounts in next_skill_shortfalls(data, key).items()
            ]
            for key in data[SKILLS] if key in definitions
        })
    me.update(skillDefinitions={key: definitions[key] for key in me["skills"] if key in definitions})
