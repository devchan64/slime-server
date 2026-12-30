"""캐릭터별 대본 형식과 무관한 실행 경계. 저장과 명령 영수증은 호출자의 트랜잭션에 속한다."""
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from app import rule_codes, story_codes
from app.domain import story_regions
from app.rule_errors import require

DATA = "data"
REQUEST = "requestId"
STATUS = "status"
STORY_POSITION = "STORY_POSITION"
FIXED_BATTLEFIELD = "battlefieldId"
BATTLE_ACTOR = "battleActor"
BATTLE_SCENE = "storySceneId"
BATTLE_REQUEST = "storyRequest"
POSITION = "position"
MAP_ID = "mapId"
CELLS = "cells"
NAME = "name"


class Venue(Enum):
    FIELD = "field"
    LOBBY = "lobby"


class Input(Protocol):
    action: str
    stepRequestId: str | None


@dataclass(frozen=True)
class Context:
    player: dict
    db: Any = None
    field: dict | None = None
    fields: dict | None = None
    now: float | None = None

    @property
    def data(self) -> dict:
        return self.player[DATA]


@dataclass(frozen=True)
class Program:
    story_id: str
    venue: Venue
    project: Callable[[Context], dict | None]
    execute: Callable[[Context, Input], dict]
    settle: Callable[[dict, dict, str], dict] | None = None
    session_allowed: Callable[[dict, dict, dict | None], bool] | None = None


def owns_story(data: dict, story_id: str) -> bool:
    """지역 미리보기나 오픈월드에서는 원래 캐릭터의 이야기를 실행하지 않는다."""
    return (story_regions.REGION_REVIEW not in data and not data.get(story_regions.OPEN_WORLD)
            and story_regions.current_story(data) == story_id)


def validate_request(step: dict | None, body: Input, *, allow_legacy=False) -> None:
    """구형 요청 생략은 이를 지원하는 대본만 허용한다. 종료된 단계는 재사용하지 않는다."""
    expected = step and step.get(REQUEST)
    require(expected and step.get(STATUS) != story_codes.COMPLETED
            and (body.stepRequestId == expected or (allow_legacy and body.stepRequestId is None)),
            rule_codes.STALE_STATE, "현재 이야기 단계를 확인하세요.")


def reached(data: dict, field_id: str | None, map_id: str, point: dict | None, cells=None) -> bool:
    if field_id != map_id:
        return False
    if cells is not None:
        return data.get(POSITION) in cells
    if point is None:
        return True
    return data.get(POSITION) == dict(column=point["column"], row=point["row"])


def require_region(data: dict, field: dict, region: dict | None) -> None:
    if region:
        point = region[POSITION]
        require(reached(data, field[NAME], point[MAP_ID], point, region.get(CELLS)),
                STORY_POSITION, "목표 지점에 도착하세요.")


class StoryEngine:
    """편별 실행기를 등록한다. 미등록 편과 다른 실행 장소로의 요청은 진행을 변경하지 않는다."""

    def __init__(self, programs: Iterable[Program]):
        self._programs = {}
        for program in programs:
            if program.story_id in self._programs:
                raise ValueError(f"중복 스토리 등록 {program.story_id}")
            self._programs[program.story_id] = program

    def resolve(self, data: dict, venue: Venue) -> Program | None:
        story_id = story_regions.current_story(data)
        program = self._programs.get(story_id)
        if program and program.venue == venue and owns_story(data, program.story_id):
            return program
        return None

    def project(self, context: Context, venue: Venue, *, session=None, owner=None) -> dict | None:
        program = self.resolve(context.data, venue)
        if not program or not self.allowed(program, context.data, session, owner):
            return None
        return program.project(context)

    @staticmethod
    def allowed(program: Program, data: dict, session: dict | None, owner: dict | None) -> bool:
        return program.session_allowed is None or (
            session is not None and program.session_allowed(data, session, owner))

    def execute(self, context: Context, body: Input, venue: Venue, *, session=None, owner=None) -> dict:
        program = self.resolve(context.data, venue)
        require(program, rule_codes.STORY_LOCKED, "현재 장소에서 진행할 수 없는 이야기입니다.")
        require(self.allowed(program, context.data, session, owner),
                rule_codes.STORY_LOCKED, "이야기 입장 조건을 확인하세요.", 403)
        return program.execute(context, body)

    def settle(self, data: dict, battle: dict, outcome: str) -> dict:
        program = self.resolve(data, Venue.FIELD)
        require(program and program.settle, rule_codes.STORY_CHANGED, "진행 중인 이야기 전투를 확인하세요.")
        return program.settle(data, battle, outcome)
