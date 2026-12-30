"""오픈월드 공적은 캐릭터별 시즌 원장에서만 합산한다. 주간 기준은 한국 시간 월요일이다."""
from datetime import datetime, timedelta

from app.domain import world_channels, world_season

LEDGER = "worldGuildLedger"
PUBLIC = "worldGuild"
DAYS = "surveyDays"
AWARDS = "awards"
POINTS = "points"
EARNED = "earnedAt"
WEEKLY_SURVEY = "weeklySurvey"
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


def record_survey(data, now, request_id, field_id):
    """최초 정밀 확인에만 호출한다. 날짜와 둘째 날의 공적을 같은 플레이어 행에 반영한다."""
    if not world_season.active(data, now):
        raise ValueError("시즌 밖의 조사 기록입니다.")
    week, day, _ = weekly_window(now)
    ledger = current_ledger(data)
    data[LEDGER] = ledger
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
