"""추적 단계는 캐릭터별로 보관하고 비용은 호출자가 연결한 계정 FP에서 차감한다."""
from hashlib import sha256

from slime_engine.geometry import grid_distance, point
from app import rule_codes, world_tracks
from app.combat_stats import LOADOUT, SLOTS, DURABILITY
from app.domain.equipment_slots import ACCESSORY_SLOTS, TOOL, ITEM_SLOT
from app.postgres_game_inventory import owned, entry, INSTANCE_ID as GEAR_ID, DEFINITION_ID, STATE_VERSION
from app.application.world_access import require_current_world
from app.domain import field_points, game_states, world_channels, world_season, world_guild, world_research
from app.domain.battle_footprint import POSITION
from app.domain.field_encounter import INSTANCE_ID, MONSTERS
from app.domain.season_goals import Goal
from app.field_monster_view import SPECIES_ID, FIELD_SPECIES, NAME, ENGLISH_NAME
from app.repositories import season_goals
from app.rule_errors import RuleError, require

ROUTE = "/v1/world/tracks"
PUBLIC = "nearbyTracks"
READS = "worldTrackReads"
RECEIPT = "tracking"
PAID = "paid"
FRESH_SECONDS = 30
CLEAR_SECONDS = 90
QUICK = 2
PRECISE = 4
MAP = "mapDefinitionId"
KIND = "traceKind"
DIRECTION = "direction"
GROUP = "groupMinimum"
FIXED = "fixed"
LENS = "survey-lens"
EQUIPPED = "equipped_slot"
RESERVED = "reservation_id"
SNAPSHOT = "definition_snapshot"


def lenses(data):
    slots = data.get(LOADOUT, {}).get(SLOTS, {})
    for index, slot in enumerate(ACCESSORY_SLOTS, 1):
        item = slots.get(slot)
        if item and item.get(DEFINITION_ID) == LENS and item.get(GEAR_ID) and item.get(DURABILITY, 0) > 0:
            yield slot, index, item


def lock_lens(db, player, body):
    """장비 잠금 대기 후에도 승인 시각을 다시 읽도록 작업 시각 판정 전에 호출한다."""
    require(body.precise, rule_codes.INVALID_EQUIPMENT, "정밀 조사에서만 관찰 렌즈를 사용할 수 있습니다.")
    selected = next(((slot, item) for slot, _, item in lenses(player["data"])
                     if item[GEAR_ID] == body.toolInstanceId), None)
    require(selected, rule_codes.INVALID_EQUIPMENT, "장착한 관찰 렌즈를 선택하세요.")
    slot, item = selected
    row = owned(db, player["id"], body.toolInstanceId)
    require(row[EQUIPPED] == slot and row[RESERVED] is None and row[SNAPSHOT][ITEM_SLOT] == TOOL
            and entry(row) == item, rule_codes.INVALID_EQUIPMENT, "렌즈 상태를 다시 확인하세요.")


def record_lens(db, player, world, body, now):
    data = player["data"]
    slot, _, item = next(row for row in lenses(data) if row[2][GEAR_ID] == body.toolInstanceId)
    db.execute("""INSERT INTO game.world_tool_use
        (world_id,season_id,player_id,request_id,track_id,map_id,completed_at,
         instance_id,definition_id,equipped_slot,state_version)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (data[world_channels.WORLD],data[world_channels.SEASON],player["id"],body.requestId,
         body.trackId,world[MAP],now,item[GEAR_ID],item[DEFINITION_ID],slot,item[STATE_VERSION]))



def lock_channel(db, player):
    require_current_world(player)
    row = db.execute(
        """SELECT c.data FROM game.channels c JOIN game.channel_directory d ON d.channel_id=c.id
           WHERE c.id=%s AND c.data->>'mapDefinitionId'=d.map_definition_id
           AND c.data->>'status'=%s FOR UPDATE OF c""",
        (player["channel"], game_states.CHANNEL_OPEN)).fetchone()
    require(row, rule_codes.CHANNEL_CLOSED, "열린 채널을 선택하세요.")
    world = row["data"]
    require(all(world.get(key) == player["data"][key] for key in (world_channels.WORLD, world_channels.SEASON)),
            rule_codes.STALE_STATE, "월드와 시즌을 확인하세요.")
    return world


def track_id(data, world, monster, trace):
    identity = (data[world_channels.WORLD], data[world_channels.SEASON], world[MAP],
                monster[INSTANCE_ID], str(trace[world_tracks.SEQUENCE]))
    return sha256(":".join(identity).encode()).hexdigest()


def stale_track_error(data, world, requested, now):
    """후속 안내는 같은 생성 개체의 현재 열람 가능한 흔적에 한정한다."""
    messages = dict(ko="주변에서 유효한 흔적을 다시 찾아보세요.", en="Search nearby for a fresh trace.")
    if data["mode"] == game_states.PLAYER_FIELD and world_season.active(data, now):
        for monster in world[MONSTERS]:
            active = world_tracks.active_traces(monster, now)
            if not active:
                continue
            replaced = monster[world_tracks.HISTORY].get(world_tracks.REPLACED, [])
            old = next((row for row in replaced if row[world_tracks.EXPIRES] > now
                        and grid_distance(data[POSITION], row[POSITION]) <= 1
                        and track_id(data, world, monster, row) == requested), None)
            if not old:
                continue
            successor = next((row for row in reversed(active)
                              if row[world_tracks.SEQUENCE] > old[world_tracks.SEQUENCE]
                              and grid_distance(data[POSITION], row[POSITION]) <= 1), None)
            if successor:
                x, y = point(successor[POSITION])
                messages = dict(ko=f"흔적이 교체됐습니다. 같은 개체가 남긴 ({x}, {y})의 새 흔적을 확인하세요. FP는 차감되지 않았습니다.",
                                en=f"Trace replaced. Check the newer trace from the same creature at ({x}, {y}). No FP spent.")
            break
    return RuleError(rule_codes.STALE_STATE, messages["ko"], messages=messages)


def nearby(data, world, now):
    """현재 칸과 인접 칸만 공개한다. 개체 ID와 내부 순번은 불투명한 식별자로 바꾼다."""
    if data["mode"] != game_states.PLAYER_FIELD or not world_season.active(data, now):
        return
    for monster in world[MONSTERS]:
        for trace in world_tracks.active_traces(monster, now):
            if grid_distance(data[POSITION], trace[POSITION]) > 1:
                continue
            yield track_id(data, world, monster, trace), trace


def offers(data, world, now):
    reads = data.get(READS, {})
    for key, trace in nearby(data, world, now):
        paid = reads.get(key, {}).get(PAID, 0)
        offer = dict(trackId=key, position=trace[POSITION], traceKind=trace[KIND],
                   freshUntil=trace[world_tracks.CREATED]+FRESH_SECONDS, clearUntil=trace[world_tracks.CREATED]+CLEAR_SECONDS,
                   expiresAt=trace[world_tracks.EXPIRES], fixed=trace[FIXED],
                   quickCost=max(0, QUICK-paid), preciseCost=PRECISE-paid)
        if paid < PRECISE:
            tools = [dict(instanceId=item[GEAR_ID], slotNumber=index) for _, index, item in lenses(data)]
            if tools:
                offer.update(surveyLenses=tools)
        yield offer


def inspect_track(db, player, world, fields, body, now):
    data = player["data"]
    require(not data.get("fieldRestStartedAt"), rule_codes.INVALID_STATE, "휴식을 종료하세요.")
    trace = next((item for key, item in nearby(data, world, now) if key == body.trackId), None)
    if not trace:
        raise stale_track_error(data, world, body.trackId, now)
    reads = {key: entry for key, entry in data.get(READS, {}).items() if entry[world_tracks.EXPIRES] > now}
    paid = reads.get(body.trackId, {}).get(PAID, 0)
    total = max(paid, PRECISE if body.precise else QUICK)
    cost = total - paid
    require(not body.toolInstanceId or cost > 0, rule_codes.INVALID_EQUIPMENT,
            "재열람에는 관찰 렌즈를 사용할 수 없습니다.")
    field_points.recover(data, now)
    require(data[field_points.BALANCE] >= cost, rule_codes.INSUFFICIENT_FP, "추적에 필요한 FP가 부족합니다.")
    data[field_points.BALANCE] -= cost
    reads[body.trackId] = dict(paid=total, expiresAt=trace[world_tracks.EXPIRES])
    data[READS] = reads
    receipt = dict(trackId=body.trackId, fpCost=cost, precise=body.precise, observedAt=now,
                   createdAt=trace[world_tracks.CREATED], direction=trace[DIRECTION], fixed=trace[FIXED],
                   expiresAt=trace[world_tracks.EXPIRES], mapId=world[MAP])
    if body.precise:
        receipt.update(speciesId=trace[SPECIES_ID], groupMinimum=trace[GROUP])
        definition = fields[world[MAP]].get(FIELD_SPECIES, {}).get(trace[SPECIES_ID])
        if definition:
            receipt.update(nameTranslations=dict(ko=definition[NAME], en=definition[ENGLISH_NAME]))
        if cost:
            if body.toolInstanceId:
                record_lens(db, player, world, body, now)
                receipt.update(toolInstanceId=body.toolInstanceId)
            world_research.observe(data, fields[world[MAP]], trace[SPECIES_ID], world[MAP], body.trackId, now)
            season_goals.record(db, player, Goal.SURVEYS, world[MAP], now)
            earned = world_guild.record_survey(data, now, str(body.requestId), world[MAP])
            receipt.update(guildPointsEarned=earned)
            season_goals.record_guild_threshold(db, player, earned, now)
    return {RECEIPT: receipt}
