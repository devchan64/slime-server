"""PostgreSQL 공개 월드. 채널과 플레이어는 공개 샘플 형식만 처리한다."""
from app.domain.player import advance_version
from app import rule_codes
from app.domain import game_states
from hashlib import sha256
import json

from psycopg.types.json import Jsonb

from app.battle_damage import roll_attack_damage
from app.battle_preparation_deadlines import synchronize_battle_preparation_deadline
from app.game_config import FORMAT, load_world
from app.postgres_accounts import require_player
from app.rule_errors import require
from slime_engine.combat import resolve_hit_damage
from slime_engine.terrain import permits_adjacent_step

WORLD_ACTION = "world"
EXPLORE_ACTION = "explore"
ATTACK_ACTION = "attack"
MOVE_ACTION = "move"
EXPLORATION_RECEIPT = "community_explore"


def channel_id(world):
    return "community:" + world["channel"]


def enter(db, player, world):
    channel = channel_id(world)
    db.execute("""INSERT INTO game.channels(id,data) VALUES (%s,%s)
                  ON CONFLICT DO NOTHING""", (channel, Jsonb(dict(world, version=0, status=game_states.CHANNEL_OPEN))))
    state = dict(format=FORMAT, version=0, coins=0, position=world["map"]["start"],
                 pendingExploration=None)
    db.execute("""INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)
                  ON CONFLICT DO NOTHING""", (player, channel, Jsonb(state)))
    encounter = world["encounter"]
    battle = dict(id="community:" + player, channel=channel, status=game_states.BATTLE_ACTIVE,
                  playerId=player, remaining=encounter["health"], format=FORMAT)
    db.execute("""INSERT INTO game.battles(id,channel,data) VALUES (%s,%s,%s)
                  ON CONFLICT DO NOTHING""", (battle["id"], channel, Jsonb(battle)))


def save_player(db, player, state):
    db.execute("UPDATE game.players SET data=%s WHERE id=%s", (Jsonb(state), player))


def execute(db, token, world, action, command=None):
    player = require_player(db, token)["user_id"]
    channel = channel_id(world)
    if action == WORLD_ACTION:
        enter(db, player, world)
    current = db.execute("SELECT data FROM game.channels WHERE id=%s", (channel,)).fetchone()
    require(current and current["data"].get("status") == game_states.CHANNEL_OPEN and
            all(current["data"].get(key) == value for key, value in world.items()),
            rule_codes.WORLD_UNAVAILABLE, "월드 설정과 저장된 채널을 확인하세요.")
    row = db.execute("""SELECT data FROM game.players WHERE id=%s AND channel=%s
                        FOR UPDATE""", (player, channel)).fetchone()
    require(row and row["data"].get("format") == FORMAT, rule_codes.INVALID_PLAYER, "공개 월드에 먼저 입장하세요.")
    state = row["data"]
    if action == EXPLORE_ACTION:
        request = str(command.requestId)
        body = [EXPLORATION_RECEIPT, {"revision": command.revision}]
        digest = sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        previous = db.execute("SELECT hash,result FROM game.commands WHERE player=%s AND request_id=%s",
                              (player, request)).fetchone()
        if previous:
            result = previous["result"]
            require(previous["hash"] == digest and result.get("kind") == EXPLORATION_RECEIPT and result["revision"] == command.revision,
                    rule_codes.IDEMPOTENCY_CONFLICT, "다른 명령에 사용한 요청 ID입니다.")
            return receipt(result)
    if action != WORLD_ACTION:
        require(command.revision == state["version"] and state["pendingExploration"] is None,
                rule_codes.STALE_STATE, "최신 월드 상태와 진행 중인 탐사를 확인하세요.")
    if action == EXPLORE_ACTION:
        result = dict(kind=EXPLORATION_RECEIPT, requestId=request, revision=command.revision,
                      reward=world["reward"], settled=False)
        db.execute("""INSERT INTO game.commands(player,request_id,hash,result,created)
                      VALUES (%s,%s,%s,%s,extract(epoch FROM clock_timestamp()))""",
                   (player, request, digest, Jsonb(result)))
        state["pendingExploration"] = request
        save_player(db, player, state)
        return receipt(result)

    encounter = world["encounter"]
    battle_id = "community:" + player
    record = db.execute("SELECT data FROM game.battles WHERE id=%s AND channel=%s FOR UPDATE",
                        (battle_id, channel)).fetchone()
    require(record and record["data"].get("format") == FORMAT and record["data"]["playerId"] == player,
            rule_codes.INVALID_BATTLE, "전투 상태를 확인하세요.")
    battle = record["data"]
    if action == MOVE_ACTION:
        dest = {"column": command.column, "row": command.row}
        require(permits_adjacent_step(state["position"], dest, world["map"]),
                rule_codes.INVALID_MOVE, "인접한 통행 가능 셀을 선택하세요.")
        state["position"] = dest
    elif action == ATTACK_ACTION:
        require(state["position"] == encounter["position"] and battle["status"] == game_states.BATTLE_ACTIVE,
                rule_codes.INVALID_ATTACK, "전투 위치와 대상을 확인하세요.")
        maximum = resolve_hit_damage(encounter["playerAttack"], encounter["defense"], False,
                                     minimum_damage=encounter["minimumDamage"], guard_divisor=encounter["guardDivisor"])
        battle["remaining"] = max(0, battle["remaining"] - roll_attack_damage(battle, maximum))
        if not battle["remaining"]:
            battle["status"] = "WON"
        db.execute("UPDATE game.battles SET data=%s WHERE id=%s", (Jsonb(battle), battle_id))
        synchronize_battle_preparation_deadline(db, battle)
    if action in (MOVE_ACTION, ATTACK_ACTION):
        advance_version(state)
        save_player(db, player, state)
    return dict(playerId=player, channel=world["channel"], coins=state["coins"], revision=state["version"],
                position=state["position"], map=world["map"], pendingExploration=state["pendingExploration"],
                encounter=dict(name=encounter["name"], position=encounter["position"], remaining=battle["remaining"]))


def receipt(result):
    return {field: result[field] for field in ("requestId", "reward", "settled")}
