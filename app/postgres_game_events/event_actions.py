"""NPC 의뢰 조회와 실행이 공유하는 명령 및 상태 계약."""
from typing import Literal, get_args

EventLanguage = Literal["ko", "en"]
KOREAN, ENGLISH = get_args(EventLanguage)

TimedEventType = Literal["season", "random"]
SEASON_EVENT, RANDOM_EVENT = get_args(TimedEventType)

MissionStatus = Literal["ACTIVE", "CANCELLED", "COMPLETED"]
MISSION_ACTIVE, MISSION_CANCELLED, MISSION_COMPLETED = get_args(MissionStatus)

Action = Literal["accept", "complete"]
ACCEPT_EVENT, COMPLETE_EVENT = get_args(Action)
EVENT_ACCEPTED = "ACCEPTED"
EVENT_COMPLETED = "COMPLETED"
EVENT_EXPIRED = "EXPIRED"
EVENT_AVAILABLE = "AVAILABLE"
EVENT_LOCKED = "LOCKED"
GIVER_REQUIRED = "GIVER_REQUIRED"
RECEIVER_REQUIRED = "RECEIVER_REQUIRED"


def required_event_npc(definition, action: Action) -> str:
    if action == ACCEPT_EVENT:
        return definition.giverNpcId
    if action == COMPLETE_EVENT:
        return definition.receiverNpcId
    raise ValueError("지원하는 기간 의뢰 명령이 아닙니다.")


def timed_event_action(status: str, has_progress: bool) -> Action | None:
    if status in (EVENT_COMPLETED, EVENT_EXPIRED):
        return None
    return COMPLETE_EVENT if has_progress else ACCEPT_EVENT
