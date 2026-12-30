"""오픈월드 공적은 캐릭터별 시즌 원장에서만 합산한다. 주간 기준은 한국 시간 월요일이다."""
from datetime import datetime, timedelta

from app.domain import story_regions, world_channels, world_season

LEDGER = "worldGuildLedger"
PUBLIC = "worldGuild"
REGIONS = "surveyRegions"
REPORTS = "worldRegionReports"
REGION_REPORT = "regionReport"
MAP = "mapId"
OBSERVED = "observedAt"
DAYS = "surveyDays"
AWARDS = "awards"
POINTS = "points"
EARNED = "earnedAt"
WEEKLY_SURVEY = "weeklySurvey"
QUEST = "guildQuest"
SEASON_QUEST = "seasonGuildQuest"
REQUIRED_DAYS = 2
FORMAL = 30
RANKS = (0, 10, FORMAL, 70, 150)


def weekly_window(now):
    local = datetime.fromtimestamp(now, world_season.SEOUL)
    monday = (local - timedelta(days=local.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return monday.date().isoformat(), local.date().isoformat(), int((monday + timedelta(days=7)).timestamp())


def current_ledger(data):
    scope = {key: data[key] for key in (world_channels.WORLD, world_channels.SEASON)}
    ledger = data.get(LEDGER)
    if ledger and all(ledger.get(key) == value for key, value in scope.items()):
        return ledger
    return scope | {DAYS: {}, AWARDS: {}}


def total(ledger):
    return sum(entry[POINTS] for entry in ledger[AWARDS].values())


def record_quest(data, now, instance_id, *, seasonal, city_id=None):
    """일반·시즌 분류가 겹쳐도 같은 의뢰 인스턴스에는 하나의 지급 키만 사용한다."""
    if not story_regions.is_world_player(data):
        return 0
    if not world_season.active(data, now) or not instance_id:
        raise ValueError("길드 의뢰의 시즌과 정산 근거를 확인하세요.")
    ledger = current_ledger(data)
    key = f"{QUEST}:{instance_id}"
    if key in ledger[AWARDS]:
        return 0
    points = 5 if seasonal else 2
    ledger[AWARDS][key] = dict(activity=SEASON_QUEST if seasonal else QUEST, points=points,
                               earnedAt=now, sourceId=instance_id, mapId=city_id)
    data[LEDGER] = ledger
    return points


def record_survey(data, now, request_id, field_id):
    """최초 정밀 확인에만 호출한다. 날짜와 둘째 날의 공적을 같은 플레이어 행에 반영한다."""
    if not world_season.active(data, now):
        raise ValueError("시즌 밖의 조사 기록입니다.")
    week, day, _ = weekly_window(now)
    ledger = current_ledger(data)
    data[LEDGER] = ledger
    # 주간 횟수를 이미 채웠거나 같은 날 다른 지역을 조사해도 최초 보고 근거는 남긴다.
    ledger.setdefault(REGIONS, {}).setdefault(field_id, dict(requestId=request_id, observedAt=now))
    days = ledger[DAYS].setdefault(week, {})
    if day in days or len(days) >= REQUIRED_DAYS:
        return 0
    days[day] = dict(requestId=request_id, mapId=field_id, observedAt=now)
    if len(days) < REQUIRED_DAYS:
        return 0
    key = f"{WEEKLY_SURVEY}:{week}"
    if key in ledger[AWARDS]:
        return 0
    ledger[AWARDS][key] = dict(activity=WEEKLY_SURVEY, points=1, earnedAt=now, sourceId=week)
    return 1


def overview(data, now):
    ledger = current_ledger(data)
    points = total(ledger)
    week, _, end = weekly_window(now)
    active = world_season.active(data, now)
    days = sorted(ledger[DAYS].get(week, {})) if active else []
    return dict(points=points, rankAt=max(rank for rank in RANKS if rank <= points),
                nextAt=next((rank for rank in RANKS if rank > points), None),
                surveyDays=days, remainingDays=REQUIRED_DAYS-len(days) if active else None,
                weekEndsAt=end if active else None,
                awards=sorted(ledger[AWARDS].values(), key=lambda item: item[EARNED], reverse=True))

RESEARCH_REPORT = "researchReport"


def report_research(data, species, now):
    """최초 보고 표시는 수첩에 남기고 공적은 보고 시점의 시즌에만 적립한다."""
    from app.domain import world_drops, world_research

    if not story_regions.is_world_player(data) or not world_season.active(data, now):
        return 0
    entry = data.get(world_drops.EVIDENCE, {}).get(species)
    if not entry or world_research.REPORTED in entry or not world_research.complete(entry):
        return 0
    ledger = current_ledger(data)
    key = f"{RESEARCH_REPORT}:{species}"
    if key in ledger[AWARDS]:
        return 0
    ledger[AWARDS][key] = dict(activity=RESEARCH_REPORT, points=1, sourceId=species, earnedAt=now)
    data[LEDGER] = ledger
    entry[world_research.REPORTED] = now
    return 1


def survey_evidence(ledger):
    """기존 주간 기록에서 확인되는 정밀 추적도 제출할 수 있다."""
    evidence = {}
    for days in ledger[DAYS].values():
        for record in days.values():
            evidence.setdefault(record[MAP], record)
    for region, record in ledger.get(REGIONS, {}).items():
        evidence.setdefault(region, record)
    return evidence


def region_notebook(data, fields):
    from app.domain import world_research

    reports = data.get(REPORTS, {})
    evidence = survey_evidence(current_ledger(data))
    return [dict(mapId=region, reportedAt=reports.get(region),
                 mapNames=fields.get(region, {}).get(world_research.MAP_VIEW, {}).get(world_research.NAMES))
            for region in sorted(reports.keys() | evidence.keys())]


def report_region(data, region, now):
    """최초 보고일만 시즌을 넘겨 보존한다. 미제출 근거와 공적은 해당 시즌에 귀속한다."""
    if not story_regions.is_world_player(data) or not world_season.active(data, now):
        return 0
    ledger = current_ledger(data)
    key = f"{REGION_REPORT}:{region}"
    record = survey_evidence(ledger).get(region)
    if not record or record[OBSERVED] > now or region in data.get(REPORTS, {}) or key in ledger[AWARDS]:
        return 0
    ledger[AWARDS][key] = dict(activity=REGION_REPORT, points=1, sourceId=region, earnedAt=now)
    data[LEDGER] = ledger
    data.setdefault(REPORTS, {})[region] = now
    return 1
