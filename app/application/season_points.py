"""승인된 성과를 원천 시즌별로 한 번 적립한다. 지급 영수증 자체가 계정의 입금 원장이다."""
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from app.application.season_equipment import freeze_candidates
from app.application.characters import require_settled_contracts
from app.channel_jobs import database_time
from app.domain import game_states, story_regions, world_season, world_channels
from app.domain.season_goals import Goal, statement
from app.player_rest import MODE, BATTLE_ID
from app.repositories import world_seasons
from app.rule_errors import RuleError

WORLD = "world_id"
SEASON = "season_id"
OWNER = "owner_id"
GOAL = "goal"
TOTAL = "total"
STATEMENT = "statement"
LIMIT = 32


def pending(db, now):
    """삭제 후에도 남는 캐릭터 귀속 행을 기준으로 무득점 계정도 포함한다."""
    return db.execute("""
        SELECT DISTINCT w.world_id,w.season_id,c.owner_id
        FROM game.world_seasons w
        JOIN game.players p ON p.data->>'worldId'=w.world_id AND p.data->>'worldSeasonId'=w.season_id
        JOIN game.story_characters c ON c.player_id=p.id
        WHERE w.ends_at<=%s AND NOT EXISTS (
            SELECT 1 FROM game.world_season_awards a WHERE
            (a.world_id,a.season_id,a.owner_id)=(w.world_id,w.season_id,c.owner_id))
        ORDER BY w.world_id,w.season_id,c.owner_id""", (now,)).fetchall()


def award(db, key):
    """계정과 삭제·재생성 전후 캐릭터를 잠근 뒤 재조회한다. 보류 시 지급 행을 만들지 않는다."""
    world, season, owner = key[WORLD], key[SEASON], key[OWNER]
    identity = (world, season, owner)
    # 선행 캐릭터 생성 트랜잭션이 커밋한 명단을 다음 쿼리에서 다시 읽는다.
    if not db.execute("SELECT id FROM game.players WHERE id=%s FOR UPDATE NOWAIT", (owner,)).fetchone():
        return None
    locked = db.execute("""
        SELECT p.id,p.data FROM game.players p
        WHERE p.id IN (SELECT player_id FROM game.story_characters WHERE owner_id=%s)
        ORDER BY p.id FOR UPDATE NOWAIT""", (owner,)).fetchall()
    existing = db.execute("""
        SELECT statement FROM game.world_season_awards
        WHERE world_id=%s AND season_id=%s AND owner_id=%s""", identity).fetchone()
    if existing:
        return existing[STATEMENT]
    now = database_time(db)
    source = db.execute("""
        SELECT starts_at,policy_version FROM game.world_seasons
        WHERE world_id=%s AND season_id=%s AND ends_at<=%s""", (world, season, now)).fetchone()
    if not source:
        return None
    characters = {row["id"]: row["data"] for row in locked if row["data"].get(world_channels.WORLD) == world
                  and row["data"].get(world_channels.SEASON) == season}
    if not characters:
        return None
    for pid, data in characters.items():
        if (data.get(world_season.START) != source[world_seasons.START]
                or data.get(world_season.VERSION) != source[world_seasons.POLICY]
                or data.get(BATTLE_ID) or data.get(world_season.BATTLE_HOLD)
                or data.get(MODE) in (game_states.PLAYER_RESERVED, game_states.PLAYER_IN_BATTLE)):
            return None
        try:
            require_settled_contracts(db, pid, now)
        except RuleError:
            return None
    evidence = db.execute("""
        SELECT player_id,goal,source_id,confirmed_at FROM game.world_season_evidence
        WHERE world_id=%s AND season_id=%s AND owner_id=%s
        ORDER BY goal,source_id,player_id""", identity).fetchall()
    if any(row["player_id"] not in characters or row[GOAL] not in Goal for row in evidence):
        return None
    active = [dict(id=pid, data=data) for pid, data in characters.items() if story_regions.is_world_player(data)]
    if len(active) > 1:
        return None
    result = statement(evidence) | dict(evidence=evidence)
    db.execute("""
        INSERT INTO game.world_season_awards(world_id,season_id,owner_id,points,statement,awarded_at)
        VALUES (%s,%s,%s,%s,%s,%s)""", (*identity, result[TOTAL], Jsonb(result), now))
    if active:
        freeze_candidates(db, owner, active[0], now)
    return result


def tick(db):
    """각 계정을 별도로 커밋한다. 다른 작업이 잠근 계정과 미결 계정을 건너뛴다."""
    completed = 0
    for key in pending(db, database_time(db)):
        try:
            with db.transaction():
                if award(db, key) is not None:
                    completed += 1
        except LockNotAvailable:
            continue
        if completed >= LIMIT:
            break
    return completed


def history(db, owner):
    rows = db.execute("""
        SELECT a.statement,a.awarded_at,w.world_id,w.season_id,w.start_year,w.annual_number
        FROM game.world_season_awards a JOIN game.world_seasons w USING(world_id,season_id)
        WHERE a.owner_id=%s ORDER BY w.starts_at DESC,w.world_id""", (owner,)).fetchall()
    orders = db.execute("""SELECT price,receipt FROM game.world_shop_orders WHERE owner_id=%s
                           ORDER BY (receipt->>'purchasedAt')::double precision DESC,request_id""", (owner,)).fetchall()
    spent = sum(order["price"] for order in orders)
    purchases = dict(purchases=[order["receipt"] for order in orders]) if orders else {}
    return dict(balance=sum(row[STATEMENT][TOTAL] for row in rows)-spent, **purchases, awards=[
        dict(worldId=row[WORLD], seasonId=row[SEASON], startYear=row[world_seasons.YEAR],
             annualNumber=row[world_seasons.NUMBER], awardedAt=row["awarded_at"], **row[STATEMENT])
        for row in rows])
