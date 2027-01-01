"""기존 파티의 조우 예약, 준비 확인, 참가자별 상태 동기화."""
from app.repositories.players import save_progress
from app.domain.player import advance_version
from app import rule_codes
from app.domain import game_states, world_season, world_drops, world_mutations
from uuid import uuid4

from psycopg.types.json import Jsonb
from app.channel_jobs import database_time
from app.postgres_game_combat import FORMAT, FP_PAYER_ID, eligible, start, player_stats
from app.postgres_game_movement import fit_spawns
from app.postgres_game_support import deploy_party
from slime_engine.field_encounter import within_field_range
from app.domain.battle_footprint import POSITION
from app.domain.field_encounter import PARTY_MEMBER_RANGE, can_engage, find_monster, in_engage_range
from app.rule_errors import require
from slime_engine.spawn import select_battle_positions
from app.domain.health_precision import display_health_ceiling


def lock_members(db, channel, ids, party_id, current=None, *, cleanup=False):
    rows = db.execute("""SELECT id,data,head,epoch,channel,active FROM game.players
        WHERE channel=%s AND id=ANY(%s) ORDER BY id FOR UPDATE SKIP LOCKED""",
        (channel,ids)).fetchall()
    if cleanup and (len(rows)!=len(ids) or any(r["active"] or r["data"].get("partyId")!=party_id for r in rows)):
        return None
    require(len(rows)==len(ids) and all(not r["active"] and r["data"].get("partyId")==party_id
            for r in rows), rule_codes.PARTY_LOCKED, "파티 구성과 진행 중인 명령을 확인하세요.")
    players = {r["id"]:r for r in rows}
    if current:
        require(current["id"] in players, rule_codes.INVALID_PARTICIPANT, "참가자가 아닙니다.")
        players[current["id"]] = current
    return players


def save_others(db, players, caller=None):
    for pid, row in players.items():
        if pid != caller:
            advance_version(row["data"])
            save_progress(db, pid, row['data'])


def connected(db, ids):
    live = db.execute("SELECT DISTINCT player FROM game.live_auto_connections WHERE player=ANY(%s)",
                      (ids,)).fetchall()
    require(len(live)==len(ids),rule_codes.PARTY_OFFLINE,"모든 참가자의 실시간 연결이 필요합니다.")


def check_members(db, players, monster, field, mode):
    connected(db,list(players))
    for row in players.values():
        data = row["data"]
        require(data["mode"]==mode and not data.get("borrowedPartyLoanIds") and data.get("position")
                and eligible(dict(data, mode=game_states.PLAYER_FIELD, partyId=None), field)
                and within_field_range(data[POSITION], monster[POSITION], PARTY_MEMBER_RANGE),
                rule_codes.INVALID_PARTICIPANT,"모든 파티원이 안전구간 밖에서 몬스터 3칸 이내에 있어야 합니다.")


def begin(players, ids, field, monster, now):
    leader = players[ids[0]]
    party_id = leader["data"]["partyId"]
    for row in players.values():
        row["data"].update(mode=game_states.PLAYER_FIELD,partyId=None)
    from app.domain import battle_learning
    from app.learning_policy import readable_policy

    battle = start(leader, field, monster, now, party=True)
    if world_drops.SNAPSHOT in battle:
        world_drops.freeze(battle, battle[world_drops.SNAPSHOT][world_drops.POLICY],
                           [(pid, pid, players[pid]["data"]) for pid in ids])
    else:
        battle[world_drops.LEVEL] = max(players[k]["data"].get(world_drops.SKILLS, {}).get(game_states.MONSTER_DISSECTION, 0) for k in ids)
    enemies = battle["units"][1:]
    try:
        positions = select_battle_positions(battle["battlefield"],len(ids),len(enemies))
    except ValueError:
        require(False,rule_codes.PARTY_FORMATION_INVALID,"전투 시작 칸이 부족합니다.")
    allies = []
    for pid,pos in zip(ids,positions["ally"],strict=True):
        player = players[pid]
        data = player["data"]
        if policy := readable_policy(data):
            battle_learning.begin(battle, pid, data, policy.lessons)
        attack,defense = player_stats(data)
        unit = dict(id=pid,side="ally",name=data["name"],position=pos,attack=attack,defense=defense,
                    range=[1,1],hp=display_health_ceiling(data))
        deploy_party(None,player,dict(units=[unit]),now,{})
        allies.append(unit)
        data.update(mode=game_states.PLAYER_IN_BATTLE,battleId=battle["id"],partyId=party_id)
        data.pop("spectatedBattleId",None)
        data.pop("spectatorResult",None)
    battle.update(units=allies+enemies,participants=ids,partyId=party_id,actorIndex=0,
                  status=game_states.BATTLE_PREPARING,ready=[],votes=[],preparationDeadline=now+30)
    battle[FP_PAYER_ID] = ids[0]
    fit_spawns(battle)
    return battle


def cancel(world, reservation, players):
    world["reservations"].pop(reservation["id"])
    for monster in world["monsters"]:
        if monster["id"]==reservation["monsterId"] and monster["state"]==game_states.MONSTER_RESERVED:
            monster["state"]=game_states.MONSTER_AVAILABLE
    for player in players.values():
        if player["data"]["mode"]==game_states.PLAYER_RESERVED:
            player["data"]["mode"]=game_states.PLAYER_FIELD


def reservation(db, player, field, world, body, kind, now):
    from app.application.battle_turn import charge_leader_turn, save_world
    pid, data = player["id"], player["data"]
    require(data["version"]==body.expectedVersion,rule_codes.STALE_STATE,"플레이어 버전을 확인하세요.")
    key = data.get("partyId")
    party = world.get("parties",{}).get(key)
    require(party and pid in party["members"] and party["leader"] in party["members"],
            rule_codes.PARTY_REQUIRED,"현재 파티를 확인하세요.")
    ids = [party["leader"]]+[p for p in party["members"] if p!=party["leader"]]
    players = lock_members(db,player["channel"],ids,key,player)
    reservations = world.setdefault("reservations",{})
    battle = None
    if kind==game_states.COMMAND_RESERVE:
        require(pid==ids[0],rule_codes.LEADER_REQUIRED,"파티장만 조우를 요청할 수 있습니다.")
        monster = find_monster(world, body.monsterId)
        require(can_engage(monster, field), rule_codes.ENCOUNTER_BUSY,"조우 가능한 몬스터를 선택하세요.")
        check_members(db,players,monster,field,game_states.PLAYER_FIELD)
        require(in_engage_range(data, monster),
                rule_codes.OUT_OF_RANGE,"파티장은 몬스터와 인접해야 합니다.")
        if len(ids)==1:
            battle = begin(players,ids,field,monster,now)
            battle.update(status=game_states.BATTLE_ACTIVE)
            charge_leader_turn(db, player, battle, now)
        else:
            rid = str(uuid4())
            reservations[rid] = dict(id=rid,partyId=key,monsterId=monster["id"],members=ids,
                instance=monster["monsterInstanceId"],ready=[pid],deadline=now+15)
            monster["state"]=game_states.MONSTER_RESERVED
            for row in players.values():
                row["data"]["mode"]=game_states.PLAYER_RESERVED
    else:
        rid = str(body.reservationId)
        res = reservations.get(rid)
        require(res and res.get("partyId")==key and res["members"]==ids and data["mode"]==game_states.PLAYER_RESERVED,
                rule_codes.RESERVATION_GONE,"유효한 예약이 없습니다.")
        if kind==game_states.COMMAND_CANCEL:
            cancel(world,res,players)
        else:
            require(now<res["deadline"],rule_codes.RESERVATION_EXPIRED,"예약 시간이 지났습니다.")
            monster = next((m for m in world["monsters"] if m["id"]==res["monsterId"]),None)
            require(monster and monster["state"]==game_states.MONSTER_RESERVED and monster["monsterInstanceId"]==res["instance"],
                    rule_codes.ENCOUNTER_CHANGED,"전투 대상이 변경되었습니다.")
            check_members(db,players,monster,field,game_states.PLAYER_RESERVED)
            if pid not in res["ready"]:
                res["ready"].append(pid)
            if set(res["ready"])==set(ids):
                battle = begin(players,ids,field,monster,now)
                del reservations[rid]
    if battle:
        db.execute("INSERT INTO game.battles(id,channel,data) VALUES (%s,%s,%s)",
                   (battle["id"],player["channel"],Jsonb(battle)))
    save_world(db,player["channel"],world)
    save_others(db,players,pid)
    return battle, None if battle else rid


def expire(db):
    from app.application.battle_turn import save_world
    now = database_time(db)
    rows = db.execute("""SELECT id,data FROM game.channels c WHERE
        EXISTS (SELECT FROM jsonb_each(c.data->'reservations') r WHERE r.value ? 'instance'
            AND least((r.value->>'deadline')::float8,(c.data->>'worldSeasonEndsAt')::float8)<=%s)
        OR EXISTS (SELECT FROM game.battles b WHERE b.channel=c.id AND b.data->>'format'=%s
            AND b.data->>'status'='PREPARING' AND least((b.data->>'preparationDeadline')::float8,(c.data->>'worldSeasonEndsAt')::float8)<=%s)
        LIMIT 32 FOR UPDATE SKIP LOCKED""",(now,FORMAT,now)).fetchall()
    for row in rows:
        channel,world = row["id"],row["data"]
        changed = False
        closing = world_season.END in world and now >= world[world_season.END]
        for res in list(world.get("reservations",{}).values()):
            if "instance" not in res or (not closing and now < res["deadline"]):
                continue
            players = lock_members(db,channel,res["members"],res["partyId"],cleanup=True)
            if not players:
                continue
            changed = True
            cancel(world,res,players)
            save_others(db,players)
        for rec in db.execute("""SELECT data FROM game.battles WHERE channel=%s AND data->>'format'=%s
                AND data->>'status'='PREPARING' AND (%s OR (data->>'preparationDeadline')::float8<=%s)
                FOR UPDATE SKIP LOCKED""",(channel,FORMAT,closing,now)).fetchall():
            battle=rec["data"]
            players=lock_members(db,channel,battle["participants"],battle["partyId"],cleanup=True)
            if not players:
                continue
            changed = True
            for player in players.values():
                if player["data"].get("battleId")==battle["id"]:
                    player["data"].update(mode=game_states.PLAYER_FIELD,battleId=None)
            for monster in world["monsters"]:
                if monster.get("battleId")==battle["id"]:
                    monster.update(state=game_states.MONSTER_AVAILABLE,battleId=None)
            battle.update(status=game_states.BATTLE_FINISHED,result=game_states.BATTLE_PREPARATION_FAILED,finishedAt=now)
            db.execute("UPDATE game.battles SET data=%s WHERE id=%s",(Jsonb(battle),battle["id"]))
            save_others(db,players)
        if changed:
            save_world(db,channel,world)


def settle_party(db, players, field, world, battle, outcome, now):
    from app.postgres_game_combat import loot
    from app.application.battle_turn import grant_result, save_world
    monster = next((m for m in world["monsters"] if m.get("battleId")==battle["id"]),None)
    require(monster and monster["state"]==game_states.MONSTER_ENGAGED and monster["id"]==battle["monsterId"]
            and monster["monsterInstanceId"]==battle["monsterInstanceId"],
            rule_codes.ENCOUNTER_CHANGED,"전투 대상을 확인하세요.")
    result = loot(battle,outcome)
    ids = sorted(players)
    count = len(ids)
    killed = sum(u["side"]==game_states.ENEMY_SIDE and not u["hp"] for u in battle["units"])
    items = {pid:{} for pid in ids}
    losses = {pid: {} for pid in ids}
    for roll, _, owner, lost in world_drops.distribution(battle):
        bag = losses[owner] if lost else items[owner]
        key = roll[world_drops.MATERIAL]
        bag[key] = bag.get(key, 0) + 1
    awards = {}
    for i,pid in enumerate(ids):
        coins = killed*((battle["drops"]["coins"]+count-1-i)//count)
        awards[pid] = dict(result, coins=coins,
            materials=[dict(materialId=k,quantity=q) for k,q in sorted(items[pid].items())])
        if world_drops.LOST_MATERIALS in result:
            awards[pid][world_drops.LOST_MATERIALS] = [
                dict(materialId=k, quantity=q) for k, q in sorted(losses[pid].items())
            ]
        grant_result(db,players[pid],field,monster,battle,outcome,awards[pid],now)
    world_mutations.count_battle(world, battle)
    battle.update(status=game_states.BATTLE_FINISHED,result=outcome,lootResult=awards,finishedAt=now)
    battle.pop("spectatorMessages",None)
    from app.postgres_game_population import respawn_delay
    monster.update(state=game_states.MONSTER_COOLDOWN,until=now+respawn_delay(db, battle["channel"], battle["respawnSeconds"], now),battleId=None,soloRespawn=True)
    save_world(db,battle["channel"],world)


def command(db, player, field, world, battle, action, now, *, locked_players=None):
    from app.application.battle_turn import charge_leader_turn, perform
    from app.postgres_game_tactics import exact_hp
    from app.domain.health_precision import write_health_hundredths
    ids = battle["participants"]
    pid = player["id"]
    require(action.turnId==battle["turnId"],rule_codes.STALE_TURN,"현재 턴을 확인하세요.")
    require(action.type!=game_states.ACTION_AUTO_PLAY and action.enabled is None,
            rule_codes.INVALID_ACTION,"파티 전투에서는 한 턴 자동 행동을 사용하세요.")
    players = locked_players or lock_members(db,player["channel"],ids,battle["partyId"],player)
    require(all(r["data"].get("battleId")==battle["id"] and r["data"]["mode"]==game_states.PLAYER_IN_BATTLE
                for r in players.values()),rule_codes.INVALID_PARTICIPANT,"파티 전투 상태를 확인하세요.")
    if battle["status"]==game_states.BATTLE_PREPARING:
        require(now<battle["preparationDeadline"],rule_codes.PREPARATION_EXPIRED,"전투 준비 시간이 지났습니다.")
    if action.type==game_states.ACTION_READY:
        require(battle["status"]==game_states.BATTLE_PREPARING and now<battle["preparationDeadline"],
                rule_codes.INVALID_STATE,"전투 준비 시간을 확인하세요.")
        connected(db,ids)
        if pid not in battle["ready"]:
            battle["ready"].append(pid)
        if set(battle["ready"])==set(ids):
            battle["status"]=game_states.BATTLE_ACTIVE
            charge_leader_turn(db, players[ids[0]], battle, now)
    else:
        require(battle["status"]==game_states.BATTLE_ACTIVE or action.type==game_states.SURRENDER_ACTION,
                rule_codes.BATTLE_PREPARING,"다른 참가자를 기다리고 있습니다.")
        require(ids[battle["actorIndex"]]==pid or action.type==game_states.SURRENDER_ACTION,
                rule_codes.NOT_YOUR_TURN,"본인의 턴을 기다리세요.")
        if action.type==game_states.SURRENDER_ACTION:
            if pid not in battle["votes"]:
                battle["votes"].append(pid)
            outcome = game_states.BATTLE_SURRENDER if set(battle["votes"])==set(ids) else None
        else:
            outcome = perform(db, player, field, world, battle, action, now, leader=players[ids[0]])
        for unit in battle["units"][:len(ids)]:
            write_health_hundredths(players[unit["id"]]["data"],exact_hp(unit),unit["maxHp"])
        if outcome:
            settle_party(db,players,field,world,battle,outcome,now)
    battle["version"] += 1
    db.execute("UPDATE game.battles SET data=%s WHERE id=%s",(Jsonb(battle),battle["id"]))
    save_others(db,players,pid)
