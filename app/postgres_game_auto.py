"""실시간 연결이 유지된 전투만 한 번에 한 행동씩 진행한다."""
import logging

from app.rule_errors import RuleError
from app.channel_jobs import database_time
from app.postgres_game_combat import FORMAT, clear_previous_guard, player_auto_step
from app.postgres_game_encounter import Action, perform, persist_battle, publish, stop_auto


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
    battle = record["data"]
    auto = battle.get("autoPlay")
    now = database_time(db)
    if (not auto or auto["nextAt"] > now or battle["version"] != row["version"]
            or battle["status"] != "ACTIVE" or battle["format"] != FORMAT
            or battle["participants"] != [player["id"]] or battle["id"] != row["id"]):
        return False
    world = channel["data"]
    field = fields.get(channel["map_definition_id"])
    live = db.execute("""SELECT 1 FROM game.live_auto_connections
        WHERE player=%s AND generation=%s AND hash=%s""",
        (player["id"], auto["generation"], auto["connection"])).fetchone()
    outcome = None
    if (cancel or not live or player["active"] or not field or field["name"] != battle["mapId"]
            or world.get("status") != "OPEN"):
        stop_auto(battle)
    else:
        clear_previous_guard(battle)
        action = Action(battleId=battle["id"], turnId=battle["turnId"], endTurn=False,
                        **player_auto_step(battle))
        outcome = perform(db, player, field, world, battle, action, now)
        auto["nextAt"] = now + (0.33 if action.type == "MOVE" else 0.45)
    persist_battle(db, player, field, world, battle, now, outcome)
    publish(db, auto, player, now)
    return True


def tick_auto(db, fields):
    rows = db.execute("""SELECT id,channel,data->'participants'->>0 AS pid,
        (data->>'version')::bigint AS version FROM game.battles
        WHERE data->>'status'='ACTIVE' AND data->>'format'=%s
        AND (data->'autoPlay'->>'nextAt')::double precision <= extract(epoch FROM clock_timestamp())
        ORDER BY (data->'autoPlay'->>'nextAt')::double precision,id LIMIT 32""", (FORMAT,)).fetchall()
    count = 0
    for row in rows:
        try:
            with db.transaction():
                count += advance(db, fields, row)
        except (RuleError, ValueError):
            # Roll back all partial changes before returning control to the player.
            logging.exception("자동전투 중단 battle=%s", row["id"])
            with db.transaction():
                advance(db, fields, row, cancel=True)
    return count
