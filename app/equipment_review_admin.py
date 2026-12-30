"""마감 승계의 누락된 전투 근거를 검증한다. 관리 DB에서 --apply를 지정한 경우에만 복구한다."""
import argparse
import json

from psycopg.types.json import Jsonb

from app.application import season_equipment as equipment
from app.application.battle_turn import WORLD_ACTORS
from app.channel_jobs import database_time
from app.db import connect
from app.domain import game_states, inheritance, world_channels, world_season
from app.domain.equipment_slots import compatible_slots, ITEM_SLOT
from app.domain.player import advance_version
from app.domain.season_goals import Goal
from app.player_rest import MODE
from app.repositories.players import save_progress

BATTLE = "battle_id"
COMPLETED = "completed_at"
FINISHED = "finishedAt"
STATUS = "status"
RESULT = "result"
LOOT = "lootResult"
PLAYER = "player_id"
DATA = "data"
ID = "id"
RECORDS = "usage_records"
RESOLVED = "resolved_at"
FROZEN = "frozen_at"
CANDIDATES = equipment.CANDIDATES
OUTCOMES = (game_states.BATTLE_WIN, game_states.BATTLE_LOSS, game_states.BATTLE_SURRENDER)


def verified_action(battle, pid, battle_id, at, victory, owned):
    """완료 시각과 직접 행동 기록이 정확히 일치해야 한다. 현재 장착품으로 빈 기록을 채우지 않는다."""
    outcome = battle.get(RESULT)
    if (battle.get(ID) != battle_id or battle.get(STATUS) != game_states.BATTLE_FINISHED
            or outcome not in OUTCOMES or (outcome == game_states.BATTLE_WIN) != victory
            or battle.get(FINISHED) != at or pid not in battle.get(WORLD_ACTORS, [])
            or pid not in battle.get(LOOT, {})):
        raise ValueError("전투 종료와 참여 근거가 일치하지 않습니다.")
    log = battle.get(equipment.USAGE, {}).get(pid)
    if not log or log.get(equipment.REVIEW) is not False or not isinstance(log.get(equipment.ITEMS), dict):
        raise ValueError("직접 행동 당시의 장착 기록이 불완전합니다.")
    slots = set()
    for iid, item in log[equipment.ITEMS].items():
        gear = owned.get(iid)
        slot = item.get(equipment.SLOT)
        version = item.get(equipment.STATE_VERSION)
        if (not gear or gear["owner_player_id"] != pid or item.get(equipment.INSTANCE_ID) != iid
                or gear[equipment.DEFINITION] != item.get(equipment.DEFINITION_ID)
                or slot in slots or slot not in compatible_slots(gear[equipment.SNAPSHOT].get(ITEM_SLOT))
                or type(version) is not int or not 1 <= version <= gear[equipment.VERSION]
                or gear["created_at"] > at):
            raise ValueError("전투 개체와 마감 당시 소유 장비를 대조할 수 없습니다.")
        slots.add(slot)
    return dict(battle_id=battle_id, completed_at=at, used_items=list(log[equipment.ITEMS].values()), needs_review=False)


def reconstruct(db, row, world, season):
    pid = row[PLAYER]
    owned = {item[ID]:item for item in row[equipment.EQUIPMENT]}
    records = {record[BATTLE]:record for record in row[RECORDS] if BATTLE in record}
    surveys = [record for record in row[RECORDS] if inheritance.SURVEY in record]
    victories = {event["source_id"]:event["confirmed_at"] for event in row["statement"]["evidence"]
                 if event[PLAYER] == pid and event["goal"] == Goal.VICTORIES.value}
    missing = {key:at for key, at in victories.items() if key not in records}
    missing.update({key:record[COMPLETED] for key, record in records.items() if record[inheritance.REVIEW]})
    if not missing:
        raise ValueError("재구성할 전투가 없습니다.")
    prefix = world_channels.channel_prefix({world_channels.WORLD:world, world_channels.SEASON:season})
    recovered = []
    for battle_id, at in sorted(missing.items()):
        battle = db.execute("""SELECT b.data,b.channel FROM game.battles b
            JOIN game.rewards r ON r.battle=b.id AND r.player=%s WHERE b.id=%s FOR SHARE OF b,r""",
            (pid,battle_id)).fetchone()
        if (not battle or not battle["channel"].startswith(prefix) or at > row[FROZEN]
                or victories.get(battle_id, at) != at or at < row["starts_at"]):
            raise ValueError("원천 시즌의 완료 전투와 보상 기록이 필요합니다.")
        record = verified_action(battle[DATA],pid,battle_id,at,battle_id in victories,owned)
        previous = records.get(battle_id)
        if previous and any(item not in record[inheritance.USED] for item in previous[inheritance.USED]):
            raise ValueError("마감 당시 사용 내역과 전투 기록이 충돌합니다.")
        records[battle_id] = record
        recovered.append(record)
    eligible = [gear for gear in owned.values() if not gear[equipment.TRANSFERRED]]
    ordered = sorted([*records.values(), *surveys], key=inheritance.usage_order)
    result = inheritance.compare(eligible,ordered,equipment.catalog()[equipment.CRAFT],[])
    if result[equipment.UNDER_REVIEW] or any(item[STATUS] != inheritance.CANDIDATE for item in result[CANDIDATES]):
        raise ValueError("장비 정의 또는 사용 근거 확인이 더 필요합니다.")
    return recovered, result[CANDIDATES]


def review(db, world, season, owner, *, apply=False):
    """준비 영수증의 동일 캐릭터만 복구하며 이미 처리한 건은 최초 복구 결과를 반환한다."""
    key = (world,season,owner)
    row = db.execute("""SELECT f.*,a.statement,w.starts_at,p.data FROM game.world_equipment_snapshots f
        JOIN game.world_season_awards a USING(world_id,season_id,owner_id)
        JOIN game.world_seasons w USING(world_id,season_id)
        JOIN game.players p ON p.id=f.player_id
        WHERE (f.world_id,f.season_id,f.owner_id)=(%s,%s,%s) FOR UPDATE OF p""", key).fetchone()
    if not row or not row["usage_under_review"]:
        raise ValueError("사용 근거가 보류된 마감 기록이 없습니다.")
    prior = db.execute("""SELECT resolved_at,candidates FROM game.world_equipment_reviews
        WHERE (world_id,season_id,owner_id)=(%s,%s,%s)""",key).fetchone()
    if prior:
        return dict(resolvedAt=prior[RESOLVED], candidateCount=len(prior[CANDIDATES]))
    data, pid = row[DATA], row[PLAYER]
    pending = data.get(world_season.INHERITANCE)
    target = data.get(world_channels.SEASON)
    if (data.get(MODE) != game_states.PLAYER_LOBBY or data.get(world_channels.WORLD) != world
            or not pending or pending[world_season.SOURCE] != season or not db.execute("""
            SELECT 1 FROM game.world_season_starts s
            WHERE (s.world_id,s.target_season_id,s.owner_id,s.player_id)=(%s,%s,%s,%s)
              AND s.starting_state->'worldInheritance'=%s
              AND NOT EXISTS (SELECT 1 FROM game.world_inheritance_choices c WHERE
                  (c.world_id,c.target_season_id,c.owner_id)=(s.world_id,s.target_season_id,s.owner_id))""",
            (world,target,owner,pid,Jsonb(pending))).fetchone()):
        raise ValueError("원래 승계 대기 캐릭터와 준비 기록을 확인하세요.")
    records, candidates = reconstruct(db,row,world,season)
    now = None
    if apply:
        now = database_time(db)
        db.execute("""INSERT INTO game.world_equipment_reviews
            (world_id,season_id,owner_id,player_id,target_season_id,resolved_at,recovered_records,candidates)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", (*key,pid,target,now,Jsonb(records),Jsonb(candidates)))
        advance_version(data)
        save_progress(db,pid,data)
    return dict(resolvedAt=now,candidateCount=len(candidates))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--world", required=True)
    parser.add_argument("--season", required=True, help="사용 기록이 누락된 원천 시즌 ID")
    parser.add_argument("--owner", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with connect() as db:
        result = review(db, **vars(args))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
