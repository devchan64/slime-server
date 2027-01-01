"""캐릭터 생성·월드 전이와 접속 회복을 플레이어 잠금 아래 처리한다."""
from app import world_fields
from app.application import tracking

from app.domain import world_channels, world_season
from app.domain.battle_stats import CATEGORY, EQUIPMENT, LONGSWORD, LONGSWORD_TECHNIQUE, MAIN_HAND
from app.combat_stats import SKILLS
from app.learning_policy import SKILL_BASELINES, grant_skill, initialize_learning
from app.longsword_identifiers import BATTLE_SKILL_LOADOUT
from app.domain import story_regions
from app.domain.battle_stats import PHYSICAL_ACTIVITY
from app import trace_story, field_story, story_fields, saenyeok_story
import calendar
import json
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
from uuid import uuid4
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from app import rule_codes, world_commands
from app.application import account_field_points
from app.application.player_events import publish
from app.application.world_access import require_season_action, replay_state, require_current_channel
from app.application.story_equipment import grant_trace_starter
from app.application.receipts import RESULT, previous_command
from app.application.sessions import lock_session, selected_roster
from app.application.travel import admitted
from app.channel_jobs import database_time
from app.content_release import collect
from app.repositories import season_goals
from app.db import connect
from app.application import world_equipment, world_points
from app.postgres_game_inventory import STARTER_SOURCE, catalog, history, refresh
from app.postgres_game_maps import safe_start_position
from app.postgres_game_population import check_seat
from app.postgres_game_progression import allocate, grow_skill
from app.postgres_game_recovery import first_aid, rest, settle, sync_town
from slime_engine.facing import DEFAULT_FACING
from slime_engine.geometry import COLUMN, COLUMNS, ROW, ROWS, point
from app.domain.field_terrain import CELLS, TERRAIN
from app.field_movement import can_step
from app.player_rest import MAP_ID, MODE, POSITION
from app.world_routes import TOWN
from app.repositories.commands import record_command
from app.rule_errors import require
from app.domain import game_states
from app.domain.equipment_slots import ITEM_SLOT, compatible_slots
from app.domain.field_points import grant_login_points, recover
from app.domain.player_precision import ATTRIBUTE_PRECISION_POLICY_VERSION
from app.domain.vitality import starting_health

SEOUL = ZoneInfo("Asia/Seoul")


STARTER_EQUIPMENT = "starterEquipment"
FIELD_STORY_EQUIPMENT = "fieldStoryEquipment"
CRAFT_EQUIPMENT = "craft"
STARTER_SLOT_SOURCE = "starter-{slot}:"


def starting_equipment(profile, rules):
    """시작 전용 장비는 생성 시점의 사본으로만 지급하고 제작 목록에는 넣지 않는다."""
    crafted = rules[CRAFT_EQUIPMENT]
    starters = profile.get(STARTER_EQUIPMENT, {})
    if starters.keys() & crafted.keys():
        raise ValueError("시작 전용 장비와 제작 장비 ID가 겹칩니다.")
    return crafted | starters


@lru_cache(maxsize=1)
def initial():
    profile = json.loads(collect()["deploy/initial-player.json"])
    rules = catalog()
    equipment = starting_equipment(profile, rules)
    loadouts = (profile[EQUIPMENT], *profile.get(FIELD_STORY_EQUIPMENT, {}).values())
    if (
        not set(profile[SKILLS]) <= rules["skillIndex"]["includes"][SKILLS].keys()
        or not set(profile[BATTLE_SKILL_LOADOUT]) <= profile[SKILLS].keys()
        or any(key not in equipment or slot not in compatible_slots(equipment[key][ITEM_SLOT])
               for loadout in loadouts for slot, key in loadout.items())
    ):
        raise ValueError("시작 스킬과 장비를 확인하세요.")
    return profile


def daily_points(data, now):
    recover(data, now)
    if data.get(game_states.PLAY_MODE) == game_states.WORLD_STORY:
        from app.postgres_game_daily import grant_season_login

        grant_season_login(data, now)
    day = datetime.fromtimestamp(now, SEOUL).date().isoformat()
    grant_login_points(data, day, now)


WORLD_START = "iseulon"
WORLD_SPEAKING = "speaking"


def world_profile(fields, points=None):
    points = points or world_points.points()
    return dict(initial(), startMapId=WORLD_START, startPosition=safe_start_position(fields[WORLD_START]),
                citizenshipCityId=WORLD_START, skills={PHYSICAL_ACTIVITY: 1, WORLD_SPEAKING: 0},
                cp=points[world_points.CP], sp=points[world_points.SP], coins=0, equipment={}, battleSkillLoadout=[])


def starting_data(pid, nickname, profile, now, *, story_pending, learning_scope):
    """생성 및 시즌 재시작을 위한 새 상태를 만든다. 계정 FP와 출석 처리는 호출자가 맡는다."""
    name, pos = profile["startMapId"], profile["startPosition"]
    start = datetime.fromtimestamp(now, SEOUL)
    end = start.replace(
        year=start.year + 1, day=min(start.day, calendar.monthrange(start.year + 1, start.month)[1])
    )
    attrs = profile["attributes"]
    data = dict(
        name=nickname,
        version=0,
        mode=game_states.PLAYER_LOBBY,
        achievementSeasonId="initial",
        attributes=attrs.copy(),
        attributeGrowthBaselines=attrs.copy(),
        attributePrecisionPolicyVersion=ATTRIBUTE_PRECISION_POLICY_VERSION,
        attributeFractionHundredths=dict.fromkeys(attrs, 0),
        skills=profile["skills"].copy(),
        skillGrowthBaselines=profile["skills"].copy(),
        battleSkillLoadout=profile["battleSkillLoadout"].copy(),
        cp=profile["cp"],
        cpGeneral=profile["cp"],
        cpSeasonal=0,
        cpLedger=[],
        sp=profile["sp"],
        spLedger=[],
        xp=0,
        coins=profile["coins"],
        hp=starting_health(attrs["body"]),
        healthRecoveryPending=False,
        achievements={},
        seasonalAchievements={},
        seasonTransitions=[],
        storyProloguePending=story_pending,
        position=pos,
        lastPosition=pos,
        lastMapId=name,
        fieldFacing=DEFAULT_FACING,
        battleId=None,
        partyId=None,
        requiresStartSpawn=True,
        initialSpawnPending=True,
        movedAt=0,
        citizenships=[
            dict(
                playerId=pid,
                cityId=profile["citizenshipCityId"],
                source="initial",
                startsAt=now,
                expiresAt=end.timestamp(),
            )
        ],
    )
    initialize_learning(data, learning_scope)
    return data


def create(db, pid, body, fields, now, *, trace=False, saenyeok=False, field_book=None, account_primary=True, dedicated=False):
    """계정 기본 행만 FP를 초기화한다. 추가 캐릭터는 소유 등록 후 입장할 때 공유 잔액을 쓴다."""
    from app.application.costumes import policy

    profile = initial()
    scope = world_channels.scope(policy()[0]) if dedicated else {}
    if dedicated:
        require(not account_primary and not (trace or saenyeok or field_book) and WORLD_START in fields,
                rule_codes.WORLD_UNAVAILABLE, "전용 캐릭터 시작 도시를 확인하세요.")
        staff = world_equipment.definition()
        require(staff, rule_codes.WORLD_UNAVAILABLE, "시작 장비를 준비 중입니다.", 409)
        profile = world_profile(fields, body.starting_points)
    if saenyeok:
        field_book = story_regions.SAENYEOK
    if trace:
        town = trace_story.TOWN
        require(trace_story.enabled() and town in fields, rule_codes.STORY_UNAVAILABLE, "트레이스 대본과 시작 도시를 확인하세요.")
        profile = dict(profile, startMapId=town, startPosition=safe_start_position(fields[town]),
                       citizenshipCityId=town, skills={PHYSICAL_ACTIVITY: 1}, battleSkillLoadout=[], equipment={})
    elif field_book:
        start = story_fields.packs().get(field_book)
        require(field_story.available(field_book, fields), rule_codes.STORY_UNAVAILABLE, "전용 필드와 대본을 확인하세요.")
        origin = start[story_fields.PLACES][0]
        profile = dict(profile, startMapId=origin[field_story.MAP],
                       startPosition=dict(column=origin[field_story.COLUMN],row=origin[field_story.ROW]),
                       skills={PHYSICAL_ACTIVITY: 1}, battleSkillLoadout=[],
                       equipment=profile.get(FIELD_STORY_EQUIPMENT, {}).get(field_book, {}))
    name = profile["startMapId"]
    pos = profile["startPosition"]
    field = fields.get(name)
    require(body.expectedVersion == 0, rule_codes.STALE_STATE, "생성 버전을 확인하세요.")
    require(field and point(pos) in field["cells"], rule_codes.WORLD_UNAVAILABLE, "시작 맵을 확인하세요.")
    channel = world_channels.channel_prefix(scope) + name if dedicated else None
    row = db.execute(
        """SELECT c.id FROM game.channels c JOIN game.channel_directory d ON d.channel_id=c.id
        WHERE d.map_definition_id=%s AND (CASE WHEN %s::text IS NULL THEN NOT starts_with(c.id,%s) ELSE c.id=%s END)
          AND c.data->>'mapDefinitionId'=d.map_definition_id
          AND c.data->>'status'='OPEN' ORDER BY c.id LIMIT 1 FOR UPDATE OF c""",
        (name, channel, world_channels.PREFIX, channel),
    ).fetchone()
    require(row, rule_codes.WORLD_UNAVAILABLE, "시작 채널을 초기화하세요.")
    learning_scope = game_states.WORLD_STORY if dedicated else (
        story_regions.TRACE if trace else field_book or story_regions.GARAM
    )
    data = starting_data(pid, body.nickname, profile, now, story_pending=not (trace or field_book),
                         learning_scope=learning_scope)
    if dedicated:
        data[world_points.STORY] = body.source_story
        data.update({key: policy()[0][key] for key in (world_season.START, world_season.VERSION)})
        # 시작 CP는 일반 잔고에만 반영한다. 길드의 누적 업적 CP와 일일 지급 기록에서는 제외한다.
        data.update(**scope, openWorldOnly=True, playMode=game_states.WORLD_STORY, storyProloguePending=False)
    if trace:
        data[story_regions.STORY_ID] = story_regions.TRACE
        data["achievementSeasonId"] = story_regions.TRACE
    elif field_book:
        data[story_regions.STORY_ID] = field_book
        data["achievementSeasonId"] = field_book
    costumes = policy()[1]
    key = profile["costumeId"]
    require(key == costumes["defaultCostumeId"], rule_codes.INVALID_STATE, "기본 의상 설정을 확인하세요.")
    spec = costumes["costumes"][key]
    data["costumeAppearance"] = dict(
        costumeId=key,
        costumeVersion=spec["version"],
        designId=spec["designId"],
        designVersion=spec["designVersion"],
    )
    if account_primary:
        daily_points(data, now)
    player = db.execute(
        """INSERT INTO game.players(id,channel,data,seen) VALUES (%s,%s,%s,%s)
        ON CONFLICT DO NOTHING RETURNING id,channel,data,active,head,epoch""",
        (pid, row["id"], Jsonb(data), now),
    ).fetchone()
    require(player, rule_codes.PLAYER_EXISTS, "이 계정에는 이미 플레이어가 있습니다.")
    if dedicated:
        world_equipment.grant(db, pid, data, now, staff)
    equipment = starting_equipment(profile, catalog())
    for slot, key in profile[EQUIPMENT].items():
        spec = equipment[key]
        # 첫 호위가 지급 출처로 연습용 롱소드를 찾아 검술 습득 후 장착한다.
        lesson_sword = slot == MAIN_HAND and spec[CATEGORY] == LONGSWORD
        source = (STARTER_SOURCE if lesson_sword else STARTER_SLOT_SOURCE.format(slot=slot)) + pid
        item = db.execute(
            """INSERT INTO game.equipment_instances(id,owner_player_id,definition_id,
            definition_version,definition_snapshot,current_durability,max_durability,created_at,
            origin_contract_id,equipped_slot) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (
                str(uuid4()),
                pid,
                key,
                spec["version"],
                Jsonb(spec),
                spec["maxDurability"],
                spec["maxDurability"],
                now,
                source,
                None if lesson_sword and LONGSWORD_TECHNIQUE not in data[SKILLS] else slot,
            ),
        ).fetchone()
        history(db, item, "ACQUIRED", source, now)
    refresh(db, player)
    return player


ENTER_WORLD = world_commands.ENTER


def recover_tower_position(data, field):
    """기존 결계탑 중심 저장만 복구하고 정상 위치와 도시 시작점은 보존한다."""
    if field.get("town") or data.get("position") != field["spawn"]["startPoint"]:
        return
    start = data["position"]
    if (start["column"], start["row"]) not in field["cells"]:
        position = safe_start_position(field)
        data.update(position=position, lastPosition=position.copy())


STORY_START_MAP = "startMapId"
STORY_START_POSITION = "startPosition"
CHANNEL_MAP = "map_definition_id"
PARTY_ID = "partyId"
FIELD_REST_STARTED = "fieldRestStartedAt"
FIRST_SPAWN = "initialSpawnPending"
LAST_POSITION = "lastPosition"
NEIGHBORS = ((1, 0), (0, 1), (-1, 0), (0, -1))


def stranded_garam_town(data, field):
    """도시 개편으로 막힌 저장 칸에서도 한 걸음이라도 나갈 수 있으면 원래 위치를 유지한다."""
    if not field.get(TOWN) or data.get(MAP_ID) != field[world_fields.NAME]:
        return False
    if (data.get(story_regions.OPEN_WORLD) or story_regions.REGION_REVIEW in data
            or story_regions.current_story(data) != story_regions.GARAM):
        return False
    if (data.get(MODE) != game_states.PLAYER_FIELD or data.get(FIRST_SPAWN)
            or data.get(PARTY_ID) or data.get(FIELD_REST_STARTED)):
        return False
    position = data.get(POSITION)
    if not isinstance(position, dict):
        return False
    x, y = position.get(COLUMN), position.get(ROW)
    if type(x) is not int or type(y) is not int or (x, y) in field[CELLS]:
        return False
    terrain = field[TERRAIN]
    if not (0 <= x < terrain[COLUMNS] and 0 <= y < terrain[ROWS]):
        return False
    return not any(can_step(field, position, dict(column=x+dx, row=y+dy)) for dx, dy in NEIGHBORS)


def can_resume(field, position):
    """저장 좌표가 통행 가능하고 현재 지형·경계에서 나갈 수 있는 칸인지 확인한다."""
    if not isinstance(position, dict):
        return False
    x, y = position.get(COLUMN), position.get(ROW)
    if type(x) is not int or type(y) is not int or (x, y) not in field[CELLS]:
        return False
    return any(can_step(field, position, dict(column=x+dx, row=y+dy)) for dx, dy in NEIGHBORS)


def world_return(data, field, *, in_field=False):
    """현재 맵 밖의 좌표를 재사용하지 않는다. 안전한 시작점도 없으면 입장 전체를 취소한다."""
    if not data.get(FIRST_SPAWN) and data.get(MAP_ID) == field["name"]:
        keys = (POSITION, LAST_POSITION) if in_field else (LAST_POSITION,)
        for key in keys:
            saved = data.get(key)
            if can_resume(field, saved):
                return dict(column=saved[COLUMN], row=saved[ROW])
    start = safe_start_position(field)
    require(can_resume(field, start), rule_codes.WORLD_UNAVAILABLE, "안전한 시작 위치를 확인하세요.")
    return start


def lobby_position(data, field):
    """첫 입장은 현재 등록 위치를 쓰고 월드 복귀 시에는 같은 맵의 유효한 마지막 위치만 복구한다."""
    if story_regions.is_world_player(data):
        position = world_return(data, field)
        data.pop(FIRST_SPAWN, None)
        return position
    if data.pop(FIRST_SPAWN, False):
        return data[POSITION]
    return safe_start_position(field)


def story_return_start(db, player, fields):
    """저장 채널이 다른 편에 속한 경우에만 복귀 후보를 구한다. 실제 이동은 채널 잠금 후 처리한다."""
    data = player["data"]
    if data.get(story_regions.OPEN_WORLD) or story_regions.REGION_REVIEW in data:
        return None
    source = db.execute("SELECT map_definition_id FROM game.channel_directory WHERE channel_id=%s",
                        (player["channel"],)).fetchone()
    if not source or story_fields.belongs_to_story(data, source[CHANNEL_MAP]):
        return None
    require(not data.get(PARTY_ID) and not data.get(FIELD_REST_STARTED),
            rule_codes.PLAYER_BUSY, "파티와 휴식 상태를 확인하세요.")
    story = story_regions.current_story(data)
    if story == story_regions.GARAM:
        profile = initial()
        name, position = profile[STORY_START_MAP], profile[STORY_START_POSITION]
    elif story == story_regions.TRACE:
        name = trace_story.TOWN
        require(name in fields, rule_codes.WORLD_UNAVAILABLE, "시작 도시를 확인하세요.")
        position = safe_start_position(fields[name])
    else:
        require(field_story.key(data), rule_codes.STORY_MAP_LOCKED, "스토리 시작 지역을 확인하세요.", 403)
        origin = story_fields.packs()[story][story_fields.PLACES][0]
        name = origin[field_story.MAP]
        position = dict(column=origin[field_story.COLUMN], row=origin[field_story.ROW])
    require(name in fields and can_resume(fields[name], position),
            rule_codes.WORLD_UNAVAILABLE, "스토리 시작 위치를 확인하세요.")
    return name, position.copy()


def transition(db, player, kind, body, fields, now, *, track_world=None):
    data = player["data"]
    require(
        not player["active"] and not data.get("battleId"),
        rule_codes.PLAYER_BUSY,
        "전투나 기존 접속을 확인하세요.",
    )
    require(body.expectedVersion == data["version"], rule_codes.STALE_STATE, "플레이어 버전을 확인하세요.")
    if kind in (ENTER_WORLD, world_commands.CHANNEL_JOIN) and data.get(story_regions.OPEN_WORLD):
        from app.costume_policy import policy

        require(story_regions.is_world_player(data) and policy()[0]["serviceStatus"] == game_states.SERIES_OPEN,
                rule_codes.WORLD_SERIES_PREPARING, "오픈월드는 준비 중입니다.", 403)
    require_current_channel(player)
    fields = world_fields.for_player(fields, data)
    if kind == ENTER_WORLD and field_story.key(data) and data["mode"] == game_states.PLAYER_LOBBY:
        # 이전 장면판 캐릭터도 첫 입장 시에만 전용 채널로 옮긴다. 기존 기록은 유지한다.
        origin = story_fields.packs()[field_story.key(data)][story_fields.PLACES][0]
        destination = origin[field_story.MAP]
        require(destination in fields, rule_codes.WORLD_UNAVAILABLE, "시작 필드를 확인하세요.")
        check_seat(db, destination, now)
        grant_skill(data, PHYSICAL_ACTIVITY, 1)
        data.setdefault(SKILL_BASELINES, {}).setdefault(PHYSICAL_ACTIVITY, 1)
        player["channel"] = destination
        data.update(position=dict(column=origin[field_story.COLUMN],row=origin[field_story.ROW]),initialSpawnPending=True)
    if kind == world_commands.SUBSTITUTE_HUNT:
        from app.postgres_game_hunting import hunt

        return hunt(data, body.encounterId, now, str(body.requestId))
    if kind in (world_commands.DELIVERY_OPEN, world_commands.DELIVERY_SUBMIT):
        from app.application import world_delivery

        return world_delivery.command(db, player, fields, body, now, kind)
    if kind in (world_commands.RESEARCH_REPORT, world_commands.REGION_REPORT, world_commands.GUILD_SETTINGS):
        from app.application import guild
        from app.application.world_access import require_current_world
        from app.domain import world_guild

        require_current_world(player)
        guild.city_for(db, fields, player, body.facilityId, now)
        if kind == world_commands.GUILD_SETTINGS:
            from app.domain import world_guild_benefits

            require(world_guild_benefits.configure(data, now, body.preferences, body.showTitle),
                    rule_codes.INVALID_STATE, "길드 등급과 선호 조건을 확인하세요.")
            return dict(guildSettingsSaved=True)
        if kind == world_commands.REGION_REPORT:
            earned = world_guild.report_region(data, body.mapId, now)
            require(earned, rule_codes.INVALID_STATE, "이번 시즌 정밀 추적과 지역 최초 보고 여부를 확인하세요.")
            season_goals.record_guild_threshold(db, player, earned, now)
            return dict(regionReport=dict(mapId=body.mapId, guildPointsEarned=earned, reportedAt=now))
        earned = world_guild.report_research(data, body.speciesId, now)
        require(earned, rule_codes.INVALID_STATE, "연구 완료와 최초 보고 여부를 확인하세요.")
        season_goals.record_guild_threshold(db, player, earned, now)
        return dict(researchReport=dict(speciesId=body.speciesId, guildPointsEarned=earned, reportedAt=now))
    if kind == world_commands.TRACK:
        return tracking.inspect_track(db, player, track_world, fields, body, now)
    if kind == world_commands.COSTUME:
        from app.application.costumes import equip

        return equip(db, player, body.costumeId)
    if kind in (world_commands.EXPLORE, world_commands.SCOUT):
        from app.postgres_game_observation import observe

        return observe(db, player, fields, body, now, kind)
    if kind in (world_commands.REST_START, world_commands.REST_STOP):
        return rest(db, player, fields, now, kind == world_commands.REST_START)
    if kind == world_commands.FIRST_AID:
        from app.postgres_game_observation import skill_location

        skill_location(db, player, fields)
        return first_aid(data, body.batchId)
    if kind == world_commands.ALLOCATE:
        return allocate(data, body.attribute)
    if kind == world_commands.GROW_SKILL:
        return grow_skill(data, body.skill)
    if kind in (world_commands.AWAY, world_commands.RESUME):
        require(
            data["mode"]
            == (game_states.PLAYER_FIELD if kind == world_commands.AWAY else game_states.PLAYER_AWAY)
            and not data.get("fieldRestStartedAt"),
            rule_codes.INVALID_STATE,
            "필드 상태를 확인하세요.",
        )
        data["mode"] = game_states.PLAYER_AWAY if kind == world_commands.AWAY else game_states.PLAYER_FIELD
        return
    require(
        data["mode"] in (game_states.PLAYER_LOBBY, game_states.PLAYER_FIELD),
        rule_codes.INVALID_STATE,
        "입장 상태를 확인하세요.",
    )
    story_start = story_return_start(db, player, fields) if kind == ENTER_WORLD else None
    destination = story_start[0] if story_start else player["channel"]
    if kind == world_commands.CHANNEL_JOIN:
        require(
            data["mode"] == game_states.PLAYER_FIELD
            and not data.get("partyId")
            and not data.get("fieldRestStartedAt"),
            rule_codes.INVALID_STATE,
            "필드에서 파티와 휴식 상태를 확인하세요.",
        )
        found = db.execute(
            """SELECT channel_id FROM game.channel_directory WHERE channel_id=%s OR address=%s""",
            (body.channelId, body.address),
        ).fetchone()
        require(found, rule_codes.NOT_FOUND, "채널을 확인하세요.", 404)
        destination = found["channel_id"]
    require(world_channels.accepts(data, destination) and world_channels.accepts(data, player["channel"]),
            rule_codes.INVALID_CONNECTION, "현재 모드와 시즌의 채널을 선택하세요.", 403)
    rows = db.execute(
        """SELECT c.id,d.map_definition_id,c.data->>'status' AS status
        FROM game.channels c JOIN game.channel_directory d ON c.id=d.channel_id
        WHERE c.id=ANY(%s) AND c.data->>'mapDefinitionId'=d.map_definition_id
        ORDER BY c.id FOR UPDATE OF c""",
        ([player["channel"], destination],),
    ).fetchall()
    by_id = {r["id"]: r for r in rows}
    require(
        destination in by_id
        and player["channel"] in by_id
        and by_id[destination]["status"] == game_states.CHANNEL_OPEN,
        rule_codes.CHANNEL_CLOSED,
        "열린 채널을 선택하세요.",
    )
    name = by_id[destination][CHANNEL_MAP]
    origin_map = by_id[player["channel"]][CHANNEL_MAP]
    require(story_fields.belongs_to_story(data, name), rule_codes.STORY_MAP_LOCKED, "현재 스토리의 채널을 선택하세요.", 403)
    if story_start:
        require(name == story_start[0] and not story_fields.belongs_to_story(data, origin_map),
                rule_codes.STATE_CHANGED, "스토리 시작 지역을 다시 확인하세요.")
    require(
        name in fields and (story_start is not None or name == origin_map),
        rule_codes.INVALID_CONNECTION,
        "같은 맵에서만 채널을 변경할 수 있습니다.",
    )
    world_entry = kind == ENTER_WORLD and story_regions.is_world_player(data)
    was_in_field = data["mode"] == game_states.PLAYER_FIELD
    previous = data.get(POSITION if was_in_field or data.get(FIRST_SPAWN) else LAST_POSITION)
    if destination != player["channel"] or data["mode"] == game_states.PLAYER_LOBBY:
        if fields[name].get("town"):
            require(
                admitted(player, name, now, fields),
                rule_codes.CITY_ENTRY_PERMIT_REQUIRED,
                "도시 입장 자격을 확인하세요.",
            )
        check_seat(db, destination, now)
        if story_start:
            data[POSITION] = story_start[1]
            data.pop(FIRST_SPAWN, None)
        elif data["mode"] == game_states.PLAYER_LOBBY:
            data["position"] = lobby_position(data, fields[name])
        data.update(
            mode=game_states.PLAYER_FIELD,
            requiresStartSpawn=False,
            lastPosition=data["position"].copy(),
            lastMapId=name,
        )
        player.update(channel=destination, head=0, epoch=player["epoch"] + 1)
        db.execute(
            "UPDATE game.players SET channel=%s,epoch=epoch+1,head=0 WHERE id=%s", (destination, player["id"])
        )
    if kind == ENTER_WORLD:
        recover_town = was_in_field and not story_start and stranded_garam_town(data, fields[name])
        if was_in_field and (world_entry or recover_town):
            position = world_return(data, fields[name], in_field=True)
            data.update(position=position, lastPosition=position.copy(), lastMapId=name)
            data.pop(FIRST_SPAWN, None)
        elif not world_entry:
            recover_tower_position(data, fields[name])
        grant_trace_starter(db, player, now)
        daily_points(data, now)
        season_goals.visit(db, player, fields[name], now)
        if (world_entry or recover_town) and previous != data[POSITION]:
            return dict(worldPositionRecovered=True)


def execute(token, fields, body, kind):
    rid = str(body.requestId)
    digest = sha256((kind + ":" + body.model_dump_json(exclude_none=kind == world_commands.TRACK)).encode()).hexdigest()
    with connect() as db:
        session = lock_session(db, token)
        player = None
        pid = session["user_id"]
        if kind != world_commands.PLAYER:
            _, player, roster = selected_roster(db, session)
            if kind == world_commands.ENTER and field_story.owns_feinn(player["data"]):
                trace_story.require_garam_clear(session, roster)
                require(field_story.available(story_regions.FEINN, fields), rule_codes.STORY_UNAVAILABLE,
                        "페인편 필드와 실행 대본을 확인하세요.")
            if kind == world_commands.ENTER and trace_story.owns_story(player["data"]):
                trace_story.require_garam_clear(session, roster)
            if saenyeok_story.owns_story(player["data"]):
                garam = next((row for row in roster if row["id"] == session["user_id"]), None)
                require(field_story.key(player["data"]) and saenyeok_story.session_allowed(player["data"], session, garam),
                        rule_codes.STORY_LOCKED, "가람편 완료 기록과 전용 필드를 확인하세요.")
            pid = player["id"]
        if kind == world_commands.SUBSTITUTE_HUNT:
            digest = sha256(
                json.dumps(
                    dict(kind=kind, **body.model_dump(mode="json")), sort_keys=True, separators=(",", ":")
                ).encode()
            ).hexdigest()
        prior = previous_command(db, pid, rid, digest, include_hunt=True, message="요청 ID를 확인하세요.")
        if prior:
            if kind == world_commands.TRACK:
                return prior[RESULT]
            return prior[RESULT] if player is None else replay_state(player, prior[RESULT])
        track_world = None
        if kind == world_commands.TRACK:
            track_world = tracking.lock_channel(db, player)
            if body.toolInstanceId:
                tracking.lock_lens(db, player, body)
        now = database_time(db)
        if player is not None:
            require_season_action(player, now)
        details = None
        if kind == world_commands.PLAYER:
            player = create(db, pid, body, fields, now)
        else:
            if kind in (
                world_commands.REST_START, world_commands.CHANNEL_JOIN, world_commands.FIRST_AID,
                world_commands.EXPLORE, world_commands.SCOUT, world_commands.SUBSTITUTE_HUNT, world_commands.TRACK,
            ):
                account_field_points.require_field_action(db, player, now)
            settle(player, fields, now)
            with account_field_points.for_command(db, player):
                details = transition(db, player, kind, body, fields, now, track_world=track_world)
            if kind in (world_commands.EXPLORE, world_commands.SCOUT, world_commands.FIRST_AID):
                from app.postgres_game_achievements import prepare, record_event
                from app.postgres_game_observation import rules

                skill = (
                    rules()[0]["rewards"][body.resourceKind]["skillId"]
                    if kind == world_commands.EXPLORE
                    else "scouting"
                    if kind == world_commands.SCOUT
                    else "first_aid"
                )
                prepare(player["data"])
                record_event(player["data"], "skill_use", rid, now, current_target_identifier=skill)
        player["data"]["lastUserActivityAt"] = now
        sync_town(player["data"], fields, now)
        db.execute("UPDATE game.players SET seen=%s WHERE id=%s", (now, pid))
        state = publish(db, session, player, now)
        result = dict(
            state=state,
            ok=True,
            playerId=pid,
            version=player["data"]["version"],
            epoch=player["epoch"],
            cursor=player["head"],
            kind=kind,
            requestId=rid,
        )
        if details:
            result.update(details)
        if kind == world_commands.TRACK:
            result.pop("state")
        record_command(db, pid, rid, digest, result, now)
        return result


def update_presence(db, session, player, activity, fields):
    require_current_channel(player)
    now = database_time(db)
    require(not player["active"], rule_codes.PLAYER_BUSY, "기존 접속을 종료하세요.")
    changed = settle(player, fields, now)
    if sync_town(player["data"], fields, now) or changed:
        publish(db, session, player, now)
    if activity:
        db.execute(
            """UPDATE game.players SET seen=%s,data=jsonb_set(data,'{lastUserActivityAt}',%s)
            WHERE id=%s""",
            (now, Jsonb(now), player["id"]),
        )
        return dict(ok=True)
    db.execute("UPDATE game.players SET seen=%s WHERE id=%s", (now, player["id"]))
    return dict(epoch=player["epoch"], cursor=player["head"])


def read_hunts(c, player, after, limit, fields, species):
    rows = c.execute(
        """SELECT id, monster_instance_id AS "monsterInstanceId",
        monster_type_id AS "monsterTypeId", battle_id AS "battleId",
        spawn_id AS "spawnId", map_id AS "mapId", quantity, result, created AS "createdAt"
        FROM game.hunt_ledger WHERE player=%s AND id>%s ORDER BY id LIMIT %s""",
        (player, after, limit + 1),
    ).fetchall()
    totals = c.execute(
        """SELECT monster_type_id AS "monsterTypeId", sum(quantity) AS quantity
        FROM game.hunt_ledger WHERE player=%s GROUP BY monster_type_id ORDER BY monster_type_id""",
        (player,),
    ).fetchall()
    current_monster_names = {}
    for current_species_total in totals:
        current_species_identifier = current_species_total["monsterTypeId"]
        current_species_definition = species[current_species_identifier]
        current_monster_names[current_species_identifier] = dict(
            ko=current_species_definition["name"], en=current_species_definition["englishName"]
        )
    current_map_names = {
        current_hunt_entry["mapId"]: fields[current_hunt_entry["mapId"]]["worldV2"]["nameTranslations"]
        for current_hunt_entry in rows[:limit]
    }
    return dict(
        entries=rows[:limit],
        totals=totals,
        monsterNames=current_monster_names,
        mapNames=current_map_names,
        nextCursor=rows[limit - 1]["id"] if len(rows) > limit else None,
    )
