"""마감 영수증과 직후 시즌의 시작 채널을 대조해 동일 캐릭터를 승계 대기 상태로 옮긴다."""
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from app.application.characters import require_settled_contracts
from app.application.world_entry import WORLD_START, starting_data, world_profile
from app.channel_jobs import database_time
from app.costume_policy import policy
from app.domain import game_states, story_regions, world_channels, world_season
from app.domain.player import VERSION
from app.player_rest import BATTLE_ID
from app.rule_errors import RuleError

PRESERVED = ("citizenships", "costumeAppearance", "ownedCostumes", "achievements",
             "achievementSeasonId", "seasonTransitions", "victoryRewardMigration", "speciesHuntMigration")
PLAYER = "player_id"
OWNER = "owner_id"
SOURCE_ID = "season_id"
NAME = "name"
LIMIT = 32


def next_character(pid, old, series, fields, now):
    """시즌 성장과 소지품은 새 프로필로 시작한다. 실제 접속 전에는 일일 보상을 지급하지 않는다."""
    data = starting_data(pid, old[NAME], world_profile(fields), now, story_pending=False)
    data.update({key: old[key] for key in PRESERVED if key in old})
    data.update(world_channels.scope(series))
    data.update({key: series[key] for key in (world_season.START, world_season.VERSION)})
    data.update(openWorldOnly=True, playMode=game_states.WORLD_STORY, version=old[VERSION]+1,
                equipmentLoadout=dict(version=1, slots={}))
    data[world_season.INHERITANCE] = {world_season.SOURCE: old[world_channels.SEASON], "preparedAt": now}
    return data


def pending(db, world, target):
    return db.execute("""
        SELECT s.owner_id,s.player_id,s.season_id FROM game.world_equipment_snapshots s
        JOIN game.world_seasons old USING(world_id,season_id)
        JOIN game.world_seasons new ON new.world_id=s.world_id AND new.starts_at=old.ends_at
        JOIN game.players p ON p.id=s.player_id AND p.data->>'worldSeasonId'=s.season_id
        WHERE s.world_id=%s AND new.season_id=%s AND p.data @> '{"openWorldOnly":true}'
          AND NOT EXISTS (SELECT 1 FROM game.world_season_starts r WHERE
            (r.world_id,r.target_season_id,r.owner_id)=(s.world_id,new.season_id,s.owner_id))
        ORDER BY s.owner_id""", (world,target)).fetchall()


def prepare(db, series, fields, row):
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
            or old.get(world_season.INHERITANCE) or old.get(world_season.BATTLE_HOLD)):
        return False
    registration = db.execute("""
        SELECT 1 FROM game.world_seasons w JOIN game.channels c ON c.id=%s
        WHERE w.world_id=%s AND w.season_id=%s AND w.starts_at=%s AND w.policy_version=%s
        AND c.data->>'status'=%s AND c.data->>'mapDefinitionId'=%s
        AND c.data->>'worldId'=w.world_id AND c.data->>'worldSeasonId'=w.season_id
        FOR UPDATE OF c NOWAIT""",
        (channel,world,target,series[world_season.START],series[world_season.VERSION],
         game_states.CHANNEL_OPEN,WORLD_START)).fetchone()
    if not registration or world_season.schedule(old)["endsAt"] != series[world_season.START]:
        return False
    now = database_time(db)
    if not world_season.active(series, now):
        return False
    try:
        require_settled_contracts(db, pid, now)
    except RuleError:
        return False
    if db.execute("SELECT 1 FROM game.system_parcels WHERE player_id=%s AND status='STORED' LIMIT 1",
                  (pid,)).fetchone():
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
    fresh = next_character(pid, old, series, fields, now)
    db.execute("""
        INSERT INTO game.world_season_starts
        (world_id,source_season_id,target_season_id,owner_id,player_id,prepared_at,source_state,starting_state)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", (world,source,target,owner,pid,now,Jsonb(old),Jsonb(fresh)))
    db.execute("""UPDATE game.equipment_instances SET retired_at=%s,equipped_slot=NULL,state_version=state_version+1
                  WHERE owner_player_id=%s AND retired_at IS NULL""", (now,pid))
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
    for row in pending(db, scope[world_channels.WORLD], scope[world_channels.SEASON]):
        try:
            with db.transaction():
                completed += int(prepare(db, series, fields, row))
        except LockNotAvailable:
            continue
        if completed >= LIMIT:
            break
    return completed
