"""마감 전투는 접속권과 무관하게 잠금 안에서 확정된 행동 하나씩 진행한다."""
from copy import deepcopy
import logging

from app import world_fields, postgres_game_coop
from app.application import account_field_points
from app.application.battle_turn import perform, persist_battle, stop_auto
from app.battle_commands import Action
from app.channel_jobs import database_time
from app.domain import game_states, world_channels, world_season
from app.domain.player import advance_version
from app.postgres_game_combat import compatible_battle, player_auto_step
from app.repositories.players import save_progress
from app.rule_errors import RuleError

HOLD = world_season.BATTLE_HOLD
PARTY_ID = "partyId"
ACTIONS = "worldClosingActions"
REVIEW_DELAY = 600
RETRY_DELAY = 60
BATCH = 32
INCONSISTENT = "BATTLE_RECORD_MISMATCH"


def pending(db, now):
    """오래 걸리는 전투가 앞쪽을 독점하지 않도록 완료한 행동 수가 적은 전투부터 읽는다."""
    return db.execute("""
        SELECT p.id AS pid,p.channel,p.data->>'battleId' AS id,b.data->'version' AS version
        FROM game.players p LEFT JOIN game.battles b ON b.id=p.data->>'battleId'
        WHERE p.data @> '{"openWorldOnly":true,"mode":"IN_BATTLE"}' AND p.data->>'battleId' IS NOT NULL
          AND (b.id IS NULL OR (b.data->>'status'='ACTIVE' AND b.data->'participants'->>0=p.id))
          AND p.data->'worldSeasonStartsAt' <= to_jsonb(%s::float8)
          AND coalesce(p.data->'worldBattleHold'->'retryAt','0'::jsonb) <= to_jsonb(%s::float8)
        ORDER BY CASE WHEN jsonb_typeof(b.data->'worldClosingActions')='array'
                      THEN jsonb_array_length(b.data->'worldClosingActions') ELSE 0 END,b.id
        LIMIT %s""", (now - world_season.DURATION, now, BATCH)).fetchall()


def hold(data, bid, end, now, reason):
    """기한은 운영 확인의 기준이다. 기한 경과만으로 승패나 보상을 만들지 않는다."""
    first_day = end + world_season.DAY
    review = first_day if now < first_day else first_day + (
        (now - first_day) // world_season.DAY + 1) * world_season.DAY
    data[HOLD] = dict(battleId=bid, reason=reason, since=end, checkedAt=now, retryAt=now + RETRY_DELAY,
                      operatorReviewAt=end + REVIEW_DELAY, nextReviewAt=review)


def save_battle_hold(db, player, bid, end, now, reason):
    """실패한 행동을 되돌린 뒤 같은 전투에 남아 있는 참가자에게만 보류를 기록한다."""
    data = player["data"]
    affected = [player]
    if data.get(PARTY_ID):
        affected.extend(db.execute("""
            SELECT p.id,p.data FROM game.players p
            JOIN game.battles b ON b.id=p.data->>'battleId' AND b.channel=p.channel
            WHERE b.id=%s AND p.channel=%s AND p.id<>%s
              AND b.data->'participants' ? p.id AND b.data->'participants'->>0=%s
              AND b.data->>'partyId'=%s AND p.data->>'partyId'=b.data->>'partyId'
              AND p.data @> '{"openWorldOnly":true,"mode":"IN_BATTLE"}'
              AND p.data->>'worldId'=%s AND p.data->>'worldSeasonId'=%s
              AND p.data->'worldSeasonStartsAt'=to_jsonb(%s::bigint)
              AND p.data->'worldSeasonPolicyVersion'=to_jsonb(%s::int)
            ORDER BY p.id FOR UPDATE OF p SKIP LOCKED""",
            (bid, player["channel"], player["id"], player["id"], data[PARTY_ID],
             data.get(world_channels.WORLD), data.get(world_channels.SEASON),
             data[world_season.START], data[world_season.VERSION])).fetchall())
    for member in affected:
        hold(member["data"], bid, end, now, reason)
        advance_version(member["data"])
        save_progress(db, member["id"], member["data"])


def step(db, player, field, world, battle, now):
    """전투와 플레이어 저장 중 하나라도 실패하면 호출자의 저장점까지 되돌린다."""
    if (not field or not battle or world.get("status") != game_states.CHANNEL_OPEN
            or battle["participants"][0] != player["id"]
            or battle["channel"] != player["channel"] or field["name"] != battle["mapId"]
            or battle["id"] != player["data"]["battleId"] or battle.get("storySceneId")
            or not world_channels.accepts(player["data"], player["channel"])):
        raise ValueError(INCONSISTENT)
    members = battle["participants"]
    party = None
    actor = player
    if len(members) > 1:
        party = postgres_game_coop.lock_members(db, player["channel"], members, battle[PARTY_ID], player, cleanup=True)
        if not party:
            return False
        for member in party.values():
            if (not world_channels.accepts(member["data"], player["channel"])
                    or world_season.schedule(member["data"]) != world_season.schedule(player["data"])):
                raise ValueError(INCONSISTENT)
        actor = party[members[battle["actorIndex"]]]
    if not account_field_points.lock_battle_account(db, player):
        return False
    stop_auto(battle)
    action = Action(battleId=battle["id"], turnId=battle["turnId"], endTurn=False, **player_auto_step(battle))
    receipt = dict(battleId=battle["id"], turnId=battle["turnId"], version=battle["version"],
                   action=action.model_dump(mode="json"), approvedAt=now)
    battle.setdefault(ACTIONS, []).append(receipt)
    # 파티 명령 실패 시 저장점이 참가자 전체의 보류 해제도 취소한다.
    for member in party.values() if party else (player,):
        member["data"].pop(HOLD, None)
    if party:
        postgres_game_coop.command(db, actor, field, world, battle, action, now, locked_players=party)
    else:
        outcome = perform(db, player, field, world, battle, action, now)
        persist_battle(db, player, field, world, battle, now, outcome)
    advance_version(actor["data"])
    save_progress(db, actor["id"], actor["data"])
    return True


def advance(db, fields, row):
    player = db.execute("""SELECT id,channel,data,head,epoch,active FROM game.players
        WHERE id=%s AND channel=%s AND data->>'battleId'=%s AND data->>'mode'='IN_BATTLE'
        FOR UPDATE SKIP LOCKED""", (row["pid"], row["channel"], row["id"])).fetchone()
    if not player:
        return False
    channel = db.execute("""SELECT c.data,d.map_definition_id FROM game.channels c
        JOIN game.channel_directory d ON d.channel_id=c.id AND d.map_definition_id=c.data->>'mapDefinitionId'
        WHERE c.id=%s FOR UPDATE OF c SKIP LOCKED""", (player["channel"],)).fetchone()
    record = db.execute("""SELECT data FROM game.battles WHERE id=%s AND channel=%s
        AND data->>'status'='ACTIVE' FOR UPDATE SKIP LOCKED""", (row["id"], player["channel"])).fetchone()
    data = player["data"]
    end = world_season.schedule(data)["endsAt"]
    now = database_time(db)
    if now < end or data.get(HOLD, {}).get("retryAt", 0) > now:
        return False
    if not channel or not record:
        # SKIP LOCKED로 건너뛴 정상 행과 실제로 끊긴 연결을 구분한다. 완료된 전투도 다시 처리하지 않는다.
        linked = db.execute("""SELECT 1 FROM game.battles b
            JOIN game.channels c ON c.id=b.channel
            JOIN game.channel_directory d ON d.channel_id=c.id AND d.map_definition_id=c.data->>'mapDefinitionId'
            WHERE b.id=%s AND b.channel=%s""", (row["id"], player["channel"])).fetchone()
        if linked:
            return False
        logging.error("시즌 전투 연결 누락 battle=%s", row["id"])
        save_battle_hold(db, player, row["id"], end, now, INCONSISTENT)
        return False
    if record["data"].get("version") != row["version"]:
        return False
    field = world_fields.for_player(fields, data).get(channel["map_definition_id"])
    try:
        with db.transaction():
            world = channel["data"]
            battle = compatible_battle(db, player, world, record["data"], field, worker=True)
            return step(db, deepcopy(player), field, world, battle, now)
    except (RuleError, ValueError, KeyError, TypeError, IndexError) as exc:
        logging.exception("시즌 전투 보류 battle=%s", row["id"])
        save_battle_hold(db, player, row["id"], end, now, exc.code if isinstance(exc, RuleError) else INCONSISTENT)
        return False


def tick(db, fields):
    count = 0
    for row in pending(db, database_time(db)):
        try:
            with db.transaction():
                count += advance(db, fields, row)
        except (ValueError, TypeError, KeyError):
            logging.exception("시즌 전투 기록 확인 필요 battle=%s", row["id"])
    return count
