"""길드 등급은 현재 시즌 공적으로 계산한다. 선호 조건은 의뢰 추첨에 관여하지 않는다."""
from app.domain import story_regions, world_guild as guild, world_season

PREFERENCES = "questPreferences"
TITLE = "showVeteranTitle"
ACTIVITY = "activity"
APPRENTICE, FORMAL, SKILLED, VETERAN = guild.RANKS[1:]
OPTIONS = ("ready", "local", "main", "random", "season")


def capacity(points):
    return 3 if points >= FORMAL else 1 if points >= APPRENTICE else 0


def configure(data, now, preferences, show_title):
    """전체 설정을 함께 검증한 뒤 저장한다. 거절하면 이전 설정을 보존한다."""
    if not story_regions.is_world_player(data) or not world_season.active(data, now):
        return False
    ledger = guild.current_ledger(data)
    points = guild.total(ledger)
    if (points < APPRENTICE or (show_title and points < VETERAN)
            or len(preferences) > capacity(points) or len(set(preferences)) != len(preferences)
            or any(option not in OPTIONS for option in preferences)):
        return False
    ledger[PREFERENCES] = list(preferences)
    ledger[TITLE] = show_title
    data[guild.LEDGER] = ledger
    return True


def regional_totals(ledger, fields):
    from app.domain import world_research

    totals = {}
    for award in ledger[guild.AWARDS].values():
        if award.get(ACTIVITY) not in (guild.QUEST, guild.SEASON_QUEST):
            continue
        # 구버전 영수증에 발급 도시가 없으면 임의로 현재 도시를 배정하지 않는다.
        region = award.get(guild.MAP)
        names = fields.get(region, {}).get(world_research.MAP_VIEW, {}).get(world_research.NAMES)
        row = totals.setdefault(region, dict(mapId=region, mapNames=names, completed=0, points=0))
        row.update(completed=row["completed"]+1, points=row[guild.POINTS]+award[guild.POINTS])
    return [totals[key] for key in sorted(totals, key=lambda region: region or "")]


def overview(data, now, fields):
    ledger = guild.current_ledger(data)
    points = guild.total(ledger) if world_season.active(data, now) else 0
    limit = capacity(points)
    return dict(limit=limit, preferences=ledger.get(PREFERENCES, [])[:limit],
                canShowTitle=points >= VETERAN, showTitle=points >= VETERAN and ledger.get(TITLE, False),
                regions=regional_totals(ledger, fields) if points >= SKILLED else None)
