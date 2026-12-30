"""개방 시 정한 한국 시간 월요일 0시와 정책 버전을 전용 캐릭터에 고정한다."""
from datetime import datetime, timedelta, timezone

from app.domain import story_regions

BATTLE_HOLD = "worldBattleHold"
INHERITANCE = "worldInheritance"
SOURCE = "sourceSeasonId"
END = "worldSeasonEndsAt"
START = "worldSeasonStartsAt"
VERSION = "worldSeasonPolicyVersion"
PUBLIC = "worldSeason"
SEOUL = timezone(timedelta(hours=9))
DAY = 86400
DURATION = 16 * 7 * DAY


def schedule(record):
    start, version = record.get(START), record.get(VERSION)
    if type(start) is not int or start < 0 or type(version) is not int or version < 1:
        raise ValueError("월드 시즌 시작 시각과 정책 버전을 확인하세요.")
    try:
        local = datetime.fromtimestamp(start, SEOUL)
        end = local + timedelta(seconds=DURATION)
    except (OverflowError, OSError, ValueError) as exc:
        raise ValueError("시즌 시각 범위를 확인하세요.") from exc
    if local.weekday() != 0 or local.hour or local.minute or local.second:
        raise ValueError("월드 시즌은 한국 시간 월요일 0시에 시작해야 합니다.")
    return dict(startsAt=start, endsAt=int(end.timestamp()), policyVersion=version)


def active(record, now, *, random_offer=False):
    """시작은 포함하고 종료는 제외한다. 랜덤 의뢰는 정확히 하루 남은 때까지 수령한다."""
    timing = schedule(record)
    return (timing["startsAt"] <= now < timing["endsAt"]
            and (not random_offer or now <= timing["endsAt"] - DAY))


def allows(data, now, *, random_offer=False):
    return not data.get(story_regions.OPEN_WORLD) or active(data, now, random_offer=random_offer)


PREPARED = "preparedAt"
DEADLINE = "choiceEndsAt"
RECOVERY = "recovery"
LOST = "previousChoiceExpired"
MINIMUM_CHOICE_TIME = 7 * DAY


def choice_window(source, source_end, available_at, previous=None):
    """정산이 지연되면 실제 준비 시각부터 7일을 보장한다. 단순 미접속은 연장하지 않는다."""
    ordinary_end = source_end + DURATION
    if previous:
        # 구형 준비 기록도 최초 준비 시각으로만 복원한다. 시즌마다 7일을 다시 부여하지 않는다.
        previous_end = previous.get(DEADLINE, max(source_end, previous[PREPARED] + MINIMUM_CHOICE_TIME))
        if previous_end > source_end:
            return dict(previous, choiceEndsAt=available_at + (previous_end-source_end), recovery=True)
    deadline = max(ordinary_end, available_at + MINIMUM_CHOICE_TIME)
    return {SOURCE: source, PREPARED: available_at, DEADLINE: deadline,
            RECOVERY: deadline > ordinary_end, LOST: bool(previous)}
