"""DB 관리 역할로만 실행한다. 운영 장애 근거가 확인된 미입장 계정 하나를 처리한다."""
import argparse
import json
import math

from app.channel_jobs import database_time
from app.db import connect
from app.domain import game_states, world_season, world_channels
from app.domain.player import advance_version
from app.player_rest import MODE
from app.repositories import choice_outages
from app.repositories.players import save_progress

OPEN = "open"
RESTORE = "restore"
DATA = "data"
PLAYER = "player_id"


def change(db, action, world, season, owner, incident, since=None):
    """캐릭터 잠금 이후 DB 시각을 사용한다. 동일 사건의 재요청은 최초 처리 시각을 유지한다."""
    if action not in (OPEN, RESTORE) or not incident.strip() or len(incident)>128:
        raise ValueError("작업과 장애 번호를 확인하세요.")
    if (action == OPEN) != (since is not None) or (since is not None and not math.isfinite(since)):
        raise ValueError("장애 시작을 등록할 때만 시작 시각을 지정하세요.")
    identity = (world, season, owner)
    key = (*identity, incident)
    row = db.execute("""
        SELECT p.data,s.starting_state,s.player_id,s.prepared_at
        FROM game.world_season_starts s JOIN game.players p ON p.id=s.player_id
        WHERE (s.world_id,s.target_season_id,s.owner_id)=(%s,%s,%s) FOR UPDATE OF p""", identity).fetchone()
    if not row:
        raise ValueError("시즌 준비 기록이 없습니다.")
    prior = db.execute("""SELECT started_at,restored_at FROM game.world_choice_outages
        WHERE (world_id,target_season_id,owner_id,incident_id)=(%s,%s,%s,%s)""", key).fetchone()
    if prior and action == OPEN and prior[choice_outages.STARTED] != since:
        raise ValueError("이미 등록한 장애의 시작 시각이 다릅니다.")
    if prior and (action == OPEN or prior[choice_outages.RESTORED] is not None):
        return prior
    data, pid = row[DATA], row[PLAYER]
    pending = data.get(world_season.INHERITANCE)
    if (not pending or data.get(MODE) != game_states.PLAYER_LOBBY or data.get(world_channels.WORLD) != world
            or data.get(world_channels.SEASON) != season or pending.get(world_season.LOST)
            or pending != row["starting_state"].get(world_season.INHERITANCE)
            or db.execute("""SELECT 1 FROM game.world_inheritance_choices
                WHERE (world_id,target_season_id,owner_id)=(%s,%s,%s)""", identity).fetchone()):
        raise ValueError("현재 승계 대기 중인 원본 캐릭터만 보정할 수 있습니다.")
    now = database_time(db)
    if action == OPEN:
        window = choice_outages.effective_window(db, pid, data)
        previous = db.execute("""SELECT max(restored_at) AS restored_at FROM game.world_choice_outages
            WHERE (world_id,target_season_id,owner_id)=(%s,%s,%s)""", identity).fetchone()
        end = world_season.schedule(data)["endsAt"]
        earliest = max(row["prepared_at"], previous[choice_outages.RESTORED] or 0)
        if not window or not earliest <= since <= now or since >= min(end,window.get(world_season.DEADLINE,end)):
            raise ValueError("장애 시작은 기존 장애와 겹치지 않는 유효한 선택 기간이어야 합니다.")
        result = db.execute("""INSERT INTO game.world_choice_outages
            (world_id,target_season_id,owner_id,incident_id,player_id,started_at,recorded_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING started_at,restored_at""", (*key,pid,since,now)).fetchone()
    else:
        if not prior:
            raise ValueError("복구할 장애가 없습니다.")
        result = db.execute("""UPDATE game.world_choice_outages SET restored_at=%s, restored_by=session_user
            WHERE (world_id,target_season_id,owner_id,incident_id)=(%s,%s,%s,%s) AND restored_at IS NULL
            RETURNING started_at,restored_at""", (now,*key)).fetchone()
    advance_version(data)
    save_progress(db, pid, data)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=(OPEN, RESTORE))
    for argument in ("--world","--season","--owner","--incident"):
        parser.add_argument(argument, required=True)
    parser.add_argument("--since", type=float, help="장애 시작 시각(유닉스 초)")
    args = parser.parse_args()
    with connect() as db:
        result = change(db, **vars(args))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
