"""행동이 성공한 트랜잭션에서만 근거를 남긴다. 계정은 잠근 캐릭터의 소유 관계에서 얻는다."""
from app.domain import story_regions, world_channels, world_guild
from app.domain.season_goals import Goal, statement


def record(db, player, goal: Goal, source_id: str, now):
    data = player["data"]
    if not story_regions.is_world_player(data):
        return
    owner = db.execute("SELECT owner_id FROM game.story_characters WHERE player_id=%s",
                       (player["id"],)).fetchone()
    if not owner:
        raise ValueError("시즌 목표의 캐릭터 소유자를 확인할 수 없습니다.")
    db.execute(
        """INSERT INTO game.world_season_evidence
           (world_id,season_id,owner_id,player_id,goal,source_id,confirmed_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (data[world_channels.WORLD], data[world_channels.SEASON], owner["owner_id"],
         player["id"], goal.value, source_id, now),
    )


def visit(db, player, field, now):
    if field.get("town"):
        record(db, player, Goal.CITIES, field["name"], now)


def account_statement(db, world, season, owner):
    rows = db.execute(
        """SELECT goal,source_id FROM game.world_season_evidence
           WHERE world_id=%s AND season_id=%s AND owner_id=%s""", (world, season, owner))
    return statement(rows)

def record_guild_threshold(db, player, earned, now):
    """이번 지급으로 한 캐릭터의 공적이 정식 등급에 도달한 경우만 근거를 남긴다."""
    if earned:
        points = world_guild.total(player["data"][world_guild.LEDGER])
        if points - earned < world_guild.FORMAL <= points:
            record(db, player, Goal.GUILD, player["id"], now)
