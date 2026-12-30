"""추적 단계는 캐릭터별로 보관하고 비용은 호출자가 연결한 계정 FP에서 차감한다."""
from hashlib import sha256

from slime_engine.geometry import grid_distance
from app import rule_codes, world_tracks
from app.application.world_access import require_current_world
from app.domain import field_points, game_states, world_channels, world_season, world_guild
from app.domain.battle_footprint import POSITION
from app.domain.field_encounter import INSTANCE_ID, MONSTERS
from app.domain.season_goals import Goal
from app.field_monster_view import SPECIES_ID, FIELD_SPECIES, NAME, ENGLISH_NAME
from app.repositories import season_goals
from app.rule_errors import require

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


def nearby(data, world, now):
    """현재 칸과 인접 칸만 공개한다. 개체 ID와 내부 순번은 불투명한 식별자로 바꾼다."""
    if data["mode"] != game_states.PLAYER_FIELD or not world_season.active(data, now):
        return
    for monster in world[MONSTERS]:
        for trace in world_tracks.active_traces(monster, now):
            if grid_distance(data[POSITION], trace[POSITION]) > 1:
                continue
            identity = (data[world_channels.WORLD], data[world_channels.SEASON], world[MAP],
                        monster[INSTANCE_ID], str(trace[world_tracks.SEQUENCE]))
            yield sha256(":".join(identity).encode()).hexdigest(), trace


def offers(data, world, now):
    reads = data.get(READS, {})
    for key, trace in nearby(data, world, now):
        paid = reads.get(key, {}).get(PAID, 0)
        yield dict(trackId=key, position=trace[POSITION], traceKind=trace[KIND],
                   freshUntil=trace[world_tracks.CREATED]+FRESH_SECONDS, clearUntil=trace[world_tracks.CREATED]+CLEAR_SECONDS,
                   expiresAt=trace[world_tracks.EXPIRES], fixed=trace[FIXED],
                   quickCost=max(0, QUICK-paid), preciseCost=PRECISE-paid)


def inspect_track(db, player, world, fields, body, now):
    data = player["data"]
    require(not data.get("fieldRestStartedAt"), rule_codes.INVALID_STATE, "휴식을 종료하세요.")
    trace = next((item for key, item in nearby(data, world, now) if key == body.trackId), None)
    require(trace, rule_codes.STALE_STATE, "주변에서 유효한 흔적을 다시 찾아보세요.")
    reads = {key: entry for key, entry in data.get(READS, {}).items() if entry[world_tracks.EXPIRES] > now}
    paid = reads.get(body.trackId, {}).get(PAID, 0)
    total = max(paid, PRECISE if body.precise else QUICK)
    cost = total - paid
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
            season_goals.record(db, player, Goal.SURVEYS, world[MAP], now)
            earned = world_guild.record_survey(data, now, str(body.requestId), world[MAP])
            receipt.update(guildPointsEarned=earned)
            if earned and world_guild.total(data[world_guild.LEDGER]) >= world_guild.FORMAL:
                season_goals.record(db, player, Goal.GUILD, player["id"], now)
    return {RECEIPT: receipt}
