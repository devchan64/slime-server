"""마감 영수증과 현재 시즌의 시작 채널을 대조해 동일 캐릭터를 승계 대기 상태로 옮긴다."""
import logging

from psycopg import IntegrityError
from app.application import world_equipment, world_points, costumes
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from app.application.characters import require_settled_contracts
from app.application.world_entry import WORLD_START, starting_data, world_profile
from app.channel_jobs import database_time
from app.costume_policy import policy
from app.domain import game_states, inheritance, story_regions, world_channels, world_season, world_drops, world_guild
from app.domain.player import VERSION
from app.domain.knowledge import MIGRATION
from app.learning_policy import SEASON_RESTART, policy_for
from app.player_rest import BATTLE_ID, MODE
from app.rule_errors import RuleError
from app.repositories.choice_outages import effective_window

PRESERVED = (world_guild.REPORTS, world_drops.EVIDENCE, world_points.STORY, "costumeAppearance", "ownedCostumes", "achievements",
             "achievementSeasonId", "seasonTransitions", "victoryRewardMigration", "speciesHuntMigration")
CITIZENSHIPS = "citizenships"
PLAYER = "player_id"
OWNER = "owner_id"
SOURCE_ID = "season_id"
NAME = "name"
LIMIT = 32


def next_character(pid, old, series, fields, now, previous, points=None):
    """시즌 성장과 소지품은 새 프로필로 시작한다. 실제 접속 전에는 일일 보상을 지급하지 않는다."""
    if MIGRATION in old:
        active = policy_for(old)
        if SEASON_RESTART not in active.starts:
            raise ValueError("새 시즌 시작 지식이 승인되지 않았습니다.")
    data = starting_data(pid, old[NAME], world_profile(fields, points), now, story_pending=False,
                         learning_scope=SEASON_RESTART)
    data.update({key: old[key] for key in PRESERVED if key in old})
    # 시민권이 없는 구형 저장본에도 최초 생성용 시민권을 다시 지급하지 않는다.
    data.update(citizenships=old.get(CITIZENSHIPS, []))
    data.update(world_channels.scope(series))
    data.update({key: series[key] for key in (world_season.START, world_season.VERSION)})
    data.update(openWorldOnly=True, playMode=game_states.WORLD_STORY, version=old[VERSION]+1,
                equipmentLoadout=dict(version=1, slots={}))
    data[world_season.INHERITANCE] = world_season.choice_window(
        old[world_channels.SEASON], world_season.schedule(old)["endsAt"], now, previous)
    return data


def pending(db, world, target):
    return db.execute("""
        SELECT s.owner_id,s.player_id,s.season_id,old.ends_at,old.policy_version FROM game.world_equipment_snapshots s
        JOIN game.world_seasons old USING(world_id,season_id)
        JOIN game.world_seasons new ON new.world_id=s.world_id AND new.starts_at>=old.ends_at
        JOIN game.players p ON p.id=s.player_id AND p.data->>'worldSeasonId'=s.season_id
        WHERE s.world_id=%s AND new.season_id=%s AND p.data @> '{"openWorldOnly":true}'
          AND NOT EXISTS (SELECT 1 FROM game.world_season_starts r WHERE
            (r.world_id,r.target_season_id,r.owner_id)=(s.world_id,new.season_id,s.owner_id))
        ORDER BY s.owner_id""", (world,target)).fetchall()


def unclaimed_start(db, world, season, owner, pid, old):
    """입장 전의 원본 준비 영수증과 선택 미확정을 함께 확인한다."""
    if old.get(MODE) != game_states.PLAYER_LOBBY:
        return False
    row = db.execute("""
        SELECT s.starting_state FROM game.world_season_starts s
        JOIN game.world_equipment_snapshots snap
          ON (snap.world_id,snap.owner_id,snap.player_id)=(s.world_id,s.owner_id,s.player_id)
         AND snap.season_id=%s
        LEFT JOIN game.world_equipment_reviews r
          ON (r.world_id,r.season_id,r.player_id)=(snap.world_id,snap.season_id,snap.player_id)
        WHERE (s.world_id,s.target_season_id,s.owner_id,s.player_id)=(%s,%s,%s,%s)
          AND (NOT snap.usage_under_review OR r.resolved_at IS NOT NULL)
          AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(r.candidates,snap.candidates)) item
                          WHERE item->>'status' IS DISTINCT FROM %s)
          AND NOT EXISTS (SELECT 1 FROM game.world_inheritance_choices c
              WHERE (c.world_id,c.target_season_id,c.owner_id)=(s.world_id,s.target_season_id,s.owner_id))
        """, (old[world_season.INHERITANCE].get(world_season.SOURCE), world, season, owner, pid,
              inheritance.CANDIDATE)).fetchone()
    return bool(row and row["starting_state"].get(world_season.INHERITANCE) == old[world_season.INHERITANCE])


def prepare(db, series, fields, row, staff):
    """준비 영수증, 이전 장비 사용 종료, 새 채널 커서와 프로필을 한 번에 커밋한다."""
    pid, owner, source = row[PLAYER], row[OWNER], row[SOURCE_ID]
    scope = world_channels.scope(series)
    world, target = scope[world_channels.WORLD], scope[world_channels.SEASON]
    channel = world_channels.channel_prefix(scope) + WORLD_START
    player = db.execute("""
        SELECT p.data FROM game.players p JOIN game.story_characters c ON c.player_id=p.id
        WHERE p.id=%s AND c.owner_id=%s AND NOT p.active FOR UPDATE OF p NOWAIT""", (pid,owner)).fetchone()
    if not player:
        return False
    old = player["data"]
    if (not story_regions.is_world_player(old) or old.get(world_channels.WORLD) != world
            or old.get(world_channels.SEASON) != source or old.get(BATTLE_ID)
            or old.get(world_season.BATTLE_HOLD) or old.get(world_season.VERSION) != row["policy_version"]):
        return False
    previous = old.get(world_season.INHERITANCE)
    if previous:
        if not unclaimed_start(db, world, source, owner, pid, old):
            return False
        previous = effective_window(db, pid, old)
        if previous is None:
            return False
    registration = db.execute("""
        SELECT 1 FROM game.world_seasons w JOIN game.channels c ON c.id=%s
        WHERE w.world_id=%s AND w.season_id=%s AND w.starts_at=%s AND w.policy_version=%s
        AND c.data->>'status'=%s AND c.data->>'mapDefinitionId'=%s
        AND c.data->>'worldId'=w.world_id AND c.data->>'worldSeasonId'=w.season_id
        FOR UPDATE OF c NOWAIT""",
        (channel,world,target,series[world_season.START],series[world_season.VERSION],
         game_states.CHANNEL_OPEN,WORLD_START)).fetchone()
    if not registration or world_season.schedule(old)["endsAt"] != row["ends_at"]:
        return False
    now = database_time(db)
    if not world_season.active(series, now):
        return False
    try:
        require_settled_contracts(db, pid, now)
    except RuleError:
        return False
    snapshot = db.execute("""
        SELECT equipment FROM game.world_equipment_snapshots
        WHERE world_id=%s AND season_id=%s AND owner_id=%s AND player_id=%s""",
        (world,source,owner,pid)).fetchone()
    items = db.execute("""
        SELECT e.*, EXISTS (SELECT 1 FROM game.world_equipment_transfers t
                             WHERE t.instance_id=e.id) AS transferred
        FROM game.equipment_instances e WHERE owner_player_id=%s AND retired_at IS NULL
        ORDER BY id FOR UPDATE OF e NOWAIT""", (pid,)).fetchall()
    if not snapshot or snapshot["equipment"] != items or any(item["reservation_id"] for item in items):
        return False
    if previous and not world_equipment.untouched(db, items, pid, old):
        # 미입장 상태인데 소유 장비가 생겼다면 이전 후보와 합치지 않고 원천을 확인한다.
        return False
    source_story = old.get(world_points.STORY)
    story = db.execute("""
        SELECT p.id,p.data FROM game.story_characters c JOIN game.players p ON p.id=c.player_id
        WHERE c.owner_id=%s AND c.season_id=%s""", (owner, source_story)).fetchone()
    points = costumes.world_qualification(story).get(world_points.POINTS) if story else None
    fresh = next_character(pid, old, series, fields, now, previous, points)
    db.execute("""
        INSERT INTO game.world_season_starts
        (world_id,source_season_id,target_season_id,owner_id,player_id,prepared_at,source_state,starting_state)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", (world,source,target,owner,pid,now,Jsonb(old),Jsonb(fresh)))
    db.execute("""UPDATE game.equipment_instances SET retired_at=%s,equipped_slot=NULL,state_version=state_version+1
                  WHERE owner_player_id=%s AND retired_at IS NULL""", (now,pid))
    world_equipment.grant(db, pid, fresh, now, staff)
    db.execute("DELETE FROM game.guild_recruitments WHERE owner_player_id=%s", (pid,))
    db.execute("UPDATE game.players SET channel=%s,epoch=epoch+1,head=0,data=%s WHERE id=%s",
               (channel,Jsonb(fresh),pid))
    return True


def tick(db, fields):
    series = policy()[0]
    if series["serviceStatus"] != game_states.SERIES_OPEN or WORLD_START not in fields:
        return 0
    scope = world_channels.scope(series)
    completed = 0
    world, target = scope[world_channels.WORLD], scope[world_channels.SEASON]
    rows = pending(db, world, target)
    if not rows:
        return 0
    staff = world_equipment.definition()
    if not staff:
        logging.warning("시즌 전환 시작 장비 미등록 world=%s target=%s pending=%d", world, target, len(rows))
        return 0
    for row in rows:
        try:
            with db.transaction():
                prepared = prepare(db, series, fields, row, staff)
            completed += int(prepared)
        except LockNotAvailable:
            continue
        except (IntegrityError, RuleError, ValueError, KeyError, TypeError, IndexError) as error:
            # 이 캐릭터의 쓰기를 모두 취소한 뒤 다음 계정을 진행한다. 연결 장애는 상위로 전파한다.
            logging.error("시즌 전환 보류 world=%s source=%s target=%s player=%s reason=%s",
                          world, row[SOURCE_ID], target, row[PLAYER], type(error).__name__)
            continue
        if completed >= LIMIT:
            break
    return completed
