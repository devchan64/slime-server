"""실시간 연결이 유지된 전투만 한 번에 한 행동씩 진행한다."""
from app import world_fields
from app.domain import game_states, world_season, story_regions
import logging

from app.rule_errors import RuleError
from app.channel_jobs import database_time
from app.postgres_game_combat import FORMAT, compatible_battle, player_auto_step, world_auto_stalled
from app.battle_commands import Action
from app.application import account_field_points
from app.application.player_events import publish
from app.application.battle_turn import perform, persist_battle, stop_auto


AUTO_BATCH = 32


def advance(db, fields, row, *, cancel=False):
    player = db.execute("""SELECT id,channel,data,head,epoch,active FROM game.players
        WHERE id=%s AND channel=%s AND data->>'battleId'=%s AND data->>'mode'='IN_BATTLE'
        FOR UPDATE SKIP LOCKED""", (row["pid"], row["channel"], row["id"])).fetchone()
    if not player:
        return False
    channel = db.execute("""SELECT c.data,d.map_definition_id FROM game.channels c
        JOIN game.channel_directory d ON d.channel_id=c.id AND d.map_definition_id=c.data->>'mapDefinitionId'
        WHERE c.id=%s FOR UPDATE OF c SKIP LOCKED""", (player["channel"],)).fetchone()
    if not channel:
        return False
    record = db.execute("""SELECT data FROM game.battles WHERE id=%s AND channel=%s
        FOR UPDATE SKIP LOCKED""", (row["id"], player["channel"])).fetchone()
    if not record:
        return False
    world = channel["data"]
    fields = world_fields.for_player(fields, player["data"])
    field = fields.get(channel["map_definition_id"])
    battle = compatible_battle(db, player, world, record["data"], field, worker=True)
    if not battle:
        return False
    auto = battle.get("autoPlay")
    now = database_time(db)
    if story_regions.is_world_player(player["data"]):
        try:
            if not world_season.active(player["data"], now):
                return False
        except ValueError:
            logging.exception("시즌 일정 확인 필요 battle=%s", row["id"])
            return False
    if (not isinstance(auto, dict) or not isinstance(auto.get("nextAt"), (int, float))
            or not isinstance(auto.get("connection"), str) or type(auto.get("generation")) is not int
            or auto["nextAt"] > now or battle["version"] != row["version"]
            or battle["status"] != game_states.BATTLE_ACTIVE or battle["format"] != FORMAT
            or battle["participants"] != [player["id"]] or battle["id"] != row["id"]):
        return False
    live = db.execute("""SELECT 1 FROM game.live_auto_connections
        WHERE player=%s AND generation=%s AND hash=%s""",
        (player["id"], auto["generation"], auto["connection"])).fetchone()
    outcome = None
    if (cancel or not live or player["active"] or not field or field["name"] != battle["mapId"]
            or world.get("status") != game_states.CHANNEL_OPEN):
        stop_auto(battle)
    else:
        # 계정 행이 다른 명령에 잠겨 있으면 턴과 예약 시각을 유지하고 다음 검사에서 다시 시도한다.
        if not account_field_points.lock_battle_account(db, player):
            return False
        command = player_auto_step(battle)
        if world_auto_stalled(battle, command):
            stop_auto(battle)
        else:
            action = Action(battleId=battle["id"], turnId=battle["turnId"], endTurn=False, **command)
            outcome = perform(db, player, field, world, battle, action, now)
            auto["nextAt"] = now + (0.33 if action.type == game_states.ACTION_MOVE else 0.45)
    persist_battle(db, player, field, world, battle, now, outcome)
    publish(db, auto, player, now)
    return True


def due_battles(db):
    """손상된 행이 앞쪽에 몰려도 다음 후보를 읽는다. 한 번에 한 묶음만 메모리에 둔다."""
    now = database_time(db)
    last_time, last_id = None, None
    while True:
        rows = db.execute("""SELECT id,channel,data->'participants'->>0 AS pid,
            data->'version' AS version, data->'autoPlay'->>'nextAt' AS due
            FROM game.battles WHERE data->>'status'='ACTIVE'
            AND (data->>'format'=%s OR NOT data ? 'format')
            AND jsonb_typeof(data->'autoPlay'->'nextAt')='number'
            AND data->'autoPlay'->'nextAt' <= to_jsonb(%s::double precision)
            AND (%s::jsonb IS NULL OR (data->'autoPlay'->'nextAt',id) > (%s::jsonb,%s))
            ORDER BY data->'autoPlay'->'nextAt',id LIMIT %s""",
            (FORMAT, now, last_time, last_time, last_id, AUTO_BATCH)).fetchall()
        yield from rows
        if len(rows) < AUTO_BATCH:
            return
        last_time, last_id = rows[-1]["due"], rows[-1]["id"]


def tick_auto(db, fields):
    count = 0
    for row in due_battles(db):
        try:
            with db.transaction():
                count += advance(db, fields, row)
        except (RuleError, ValueError):
            # Roll back all partial changes before returning control to the player.
            logging.exception("자동전투 중단 battle=%s", row["id"])
            with db.transaction():
                advance(db, fields, row, cancel=True)
        if count >= AUTO_BATCH:
            break
    return count
