"""채널 초기화의 공통 잠금 안에서 한국 개시 연도별 관리번호를 한 번 배정한다."""
from datetime import datetime

from app.domain import world_channels, world_season

YEAR = "start_year"
NUMBER = "annual_number"
START = "starts_at"
END = "ends_at"
POLICY = "policy_version"


def register(db, series):
    scope = world_channels.scope(series)
    world, season = scope[world_channels.WORLD], scope[world_channels.SEASON]
    timing = world_season.schedule(series)
    start, end, version = timing["startsAt"], timing["endsAt"], timing["policyVersion"]
    year = datetime.fromtimestamp(start, world_season.SEOUL).year
    previous = db.execute(
        "SELECT * FROM game.world_seasons WHERE world_id=%s AND season_id=%s",
        (world, season)).fetchone()
    if previous:
        if (previous[START], previous[END], previous[POLICY]) != (start, end, version):
            raise ValueError("이미 등록한 시즌의 일정과 정책은 변경할 수 없습니다.")
        return
    latest = db.execute(
        "SELECT * FROM game.world_seasons WHERE world_id=%s ORDER BY starts_at DESC LIMIT 1",
        (world,)).fetchone()
    if latest and start != latest[END]:
        raise ValueError("다음 시즌은 직전 시즌의 종료 시각에 시작해야 합니다.")
    number = latest[NUMBER]+1 if latest and latest[YEAR] == year else 1
    db.execute(
        """INSERT INTO game.world_seasons
           (world_id,season_id,starts_at,ends_at,policy_version,start_year,annual_number)
           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (world, season, start, end, version, year, number))


def public_number(db, data):
    """기존 미등록 기록에는 현재 연도나 임의의 순번을 붙이지 않는다."""
    row = db.execute(
        """SELECT start_year,annual_number FROM game.world_seasons
           WHERE world_id=%s AND season_id=%s AND starts_at=%s""",
        (data[world_channels.WORLD], data[world_channels.SEASON], data[world_season.START])).fetchone()
    return dict(startYear=row[YEAR], annualNumber=row[NUMBER]) if row else {}
