"""승인된 성과를 원천 시즌별로 한 번 적립한다. 지급 영수증 자체가 계정의 입금 원장이다."""
import logging
from math import isfinite

from psycopg import IntegrityError
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from app.application.season_equipment import freeze_candidates
from app.application.season_workshop import settle_workshop_contracts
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
PLAYER = "player_id"
CONFIRMED = "confirmed_at"
SOURCE = "source_id"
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


def valid_evidence(row, characters, source, now):
    """마감 후 결과가 확정되는 진행 전투만 종료 시각 이후의 근거를 허용한다."""
    if row[PLAYER] not in characters or row[GOAL] not in Goal or not row[SOURCE].strip():
        return False
    if row[GOAL] == Goal.GUILD and row[SOURCE] != row[PLAYER]:
        return False
    confirmed = row[CONFIRMED]
    return (isfinite(confirmed) and source[world_seasons.START] <= confirmed <= now
            and (confirmed < source[world_seasons.END] or row[GOAL] == Goal.VICTORIES))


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
        SELECT starts_at,ends_at,policy_version FROM game.world_seasons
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
    evidence = db.execute("""
        SELECT player_id,goal,source_id,confirmed_at FROM game.world_season_evidence
        WHERE world_id=%s AND season_id=%s AND owner_id=%s
        ORDER BY goal,source_id,player_id""", identity).fetchall()
    if any(not valid_evidence(row, characters, source, now) for row in evidence):
        logging.error("시즌 실적 근거 불일치 world=%s season=%s owner=%s", world, season, owner)
        return None
    active = [dict(id=pid, data=data) for pid, data in characters.items() if story_regions.is_world_player(data)]
    if len(active) > 1:
        return None
    # 미확정 계약이 있으면 앞서 처리한 결과물도 되돌리고 다음 정산에서 다시 대조한다.
    try:
        with db.transaction():
            for player in active:
                settle_workshop_contracts(db, player, source, now)
            for pid in characters:
                require_settled_contracts(db, pid, now)
    except RuleError:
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
                result = award(db, key)
            completed += int(result is not None)
        except LockNotAvailable:
            continue
        except (IntegrityError, RuleError, ValueError, KeyError, TypeError, IndexError) as error:
            # 장비 원본과 지급 영수증을 함께 롤백한 뒤 다른 계정의 정산을 계속한다.
            logging.error("시즌 포인트 정산 보류 world=%s season=%s owner=%s reason=%s",
                          key[WORLD], key[SEASON], key[OWNER], type(error).__name__)
            continue
        if completed >= LIMIT:
            break
    return completed


def history(db, owner):
    """동일한 조회 시점으로 지급·미정산·구매를 구분한다. 대기 건은 잔액에 포함하지 않는다."""
    snapshot = db.execute("""
        WITH owned AS (
            SELECT DISTINCT p.data->>'worldId' AS world_id, p.data->>'worldSeasonId' AS season_id
            FROM game.story_characters c JOIN game.players p ON p.id=c.player_id
            WHERE c.owner_id=%s AND p.data ? 'worldSeasonId'
        ), seasons AS (
            SELECT w.world_id,w.season_id,w.start_year,w.annual_number,w.starts_at,
                   a.statement,a.awarded_at
            FROM game.world_seasons w
            LEFT JOIN game.world_season_awards a ON a.world_id=w.world_id AND a.season_id=w.season_id
                AND a.owner_id=%s
            LEFT JOIN owned o ON o.world_id=w.world_id AND o.season_id=w.season_id
            WHERE a.owner_id IS NOT NULL OR (o.world_id IS NOT NULL AND w.ends_at<=%s)
        )
        SELECT (SELECT jsonb_agg(s ORDER BY s.starts_at DESC,s.world_id) FROM seasons s) AS seasons,
               (SELECT jsonb_agg(receipt ORDER BY (receipt->>'purchasedAt')::double precision DESC,request_id)
                FROM game.world_shop_orders WHERE owner_id=%s) AS purchases,
               (SELECT coalesce(sum(price),0) FROM game.world_shop_orders WHERE owner_id=%s) AS spent
        """, (owner, owner, database_time(db), owner, owner)).fetchone()
    awards, waiting = [], []
    for row in snapshot["seasons"] or []:
        identity = dict(worldId=row[WORLD], seasonId=row[SEASON], startYear=row[world_seasons.YEAR],
                        annualNumber=row[world_seasons.NUMBER])
        if row[STATEMENT] is None:
            waiting.append(identity)
        else:
            awards.append(dict(identity, awardedAt=row["awarded_at"], **row[STATEMENT]))
    result = dict(balance=sum(item[TOTAL] for item in awards)-snapshot["spent"], awards=awards)
    if waiting:
        result.update(pendingSeasons=waiting)
    if snapshot["purchases"]:
        result.update(purchases=snapshot["purchases"])
    return result
