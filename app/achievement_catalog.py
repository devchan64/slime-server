"""업적 진행과 일일 지급에서 공유하는 업적 정의 검증."""

from app.domain import achievement_codes
from functools import lru_cache
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.content_release import collect
from app.monster_profiles import profiles
from app.postgres_game_inventory import catalog

PATH = Path(__file__).resolve().parent.parent / "ledger" / "achievements" / "index.yaml"


Identifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]


Positive = Annotated[int, Field(gt=0)]


AchievementCatalogIdentifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*$")]


HUNT_SP_BY_TARGET = {1: 1, 10: 1, 100: 1, 1000: 0, 10000: 0}


@lru_cache(maxsize=1)
def skills():
    files = collect()
    return {
        k: yaml.safe_load(files["ledger/skills/" + v])["data"]
        for k, v in catalog()["skillIndex"]["includes"]["skills"].items()
    }


def monster_definition(key):
    if key not in profiles()[2]:
        raise ValueError("업적 대상 몬스터를 확인하세요.")
    return profiles()[2][key]


def read_catalog(path):
    files = collect()
    index = yaml.safe_load(files["ledger/achievements/" + path.name])["data"]
    return dict(
        version=index["version"],
        achievements={
            key: yaml.safe_load(files["ledger/achievements/" + value])["data"]
            for key, value in index["includes"]["achievements"].items()
        },
    )


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class Criterion(StrictModel):
    description: Annotated[str, Field(min_length=1)]
    englishDescription: Annotated[str, Field(min_length=1, pattern=r"\S")]
    event: achievement_codes.AchievementEvent
    eventId: Annotated[str, Field(min_length=1, pattern=r"^[a-z][a-z0-9_-]*$")] | None = None
    target: Positive

    @model_validator(mode="after")
    def validate_event_completion_condition(self):
        if (self.event in {achievement_codes.EVENT_COMPLETED, achievement_codes.SPECIES_HUNT, achievement_codes.SKILL_USE}) != (self.eventId is not None):
            raise ValueError("이벤트 완료·사냥·스킬 사용 조건에는 대상 ID가 필요합니다.")
        if self.event in {achievement_codes.EVENT_COMPLETED} and self.target != 1:
            raise ValueError("일회 완료 이벤트의 업적 목표는 1이어야 합니다.")
        if self.event == achievement_codes.SKILL_USE:
            if self.eventId not in skills() or self.target not in (1, 10, 100):
                raise ValueError("스킬 사용 업적에는 등록 스킬과 1·10·100회 목표가 필요합니다.")
        if self.event == achievement_codes.SPECIES_HUNT:
            if self.target not in HUNT_SP_BY_TARGET:
                raise ValueError("종별 처치 업적 목표는 1·10·100·1000·10000마리여야 합니다.")
            monster_definition(self.eventId)
        return self


class Achievement(StrictModel):
    scope: achievement_codes.AchievementScope
    repeat: achievement_codes.RepeatPolicy = achievement_codes.ONCE
    name: Annotated[str, Field(min_length=1)]
    englishName: Annotated[str, Field(min_length=1, pattern=r"\S")]
    revision: Positive
    cp: Annotated[int, Field(ge=0)]
    sp: Annotated[int, Field(ge=0)] = 0
    skills: list[Identifier] = Field(default_factory=list)
    completionRecordOnly: bool = False
    checklist: Annotated[dict[Identifier, Criterion], Field(min_length=1)]

    @model_validator(mode="after")
    def rewards(self):
        current_skill_criteria = [
            current_criterion
            for current_criterion in self.checklist.values()
            if current_criterion.event == achievement_codes.SKILL_USE
        ]
        if current_skill_criteria and (
            self.scope != achievement_codes.SEASONAL
            or self.repeat != achievement_codes.ONCE
            or len(self.checklist) != 1
            or self.cp != 1
            or self.sp != 1
            or self.skills
        ):
            raise ValueError("스킬 사용 업적은 시즌별 일회 업적이며 1 CP와 1 SP를 지급합니다.")
        current_hunt_criteria = [
            current_criterion
            for current_criterion in self.checklist.values()
            if current_criterion.event == achievement_codes.SPECIES_HUNT
        ]
        if current_hunt_criteria and (
            self.scope not in (achievement_codes.GENERAL, achievement_codes.SEASONAL)
            or self.repeat != achievement_codes.ONCE
            or len(self.checklist) != 1
            or self.cp != 1
            or self.sp != HUNT_SP_BY_TARGET[current_hunt_criteria[0].target]
            or self.skills
        ):
            raise ValueError("종별 사냥은 단계당 1 CP를 지급하고 100마리 이하 단계에만 1 SP를 지급합니다.")
        daily_login_criteria = [
            current_criterion
            for current_criterion in self.checklist.values()
            if current_criterion.event == achievement_codes.DAILY_LOGIN
        ]
        if self.repeat == achievement_codes.DAILY or daily_login_criteria:
            if (
                self.repeat != achievement_codes.DAILY
                or self.scope != achievement_codes.SEASONAL
                or len(self.checklist) != 1
                or len(daily_login_criteria) != 1
                or daily_login_criteria[0].target != 1
                or self.skills
            ):
                raise ValueError("일일 업적은 시즌 로그인 1회와 포인트 보상만 허용합니다.")
        if self.completionRecordOnly and (
            self.scope != achievement_codes.GENERAL
            or self.repeat != achievement_codes.ONCE
            or self.cp != 0
            or self.sp != 0
            or self.skills
            or len(self.checklist) != 1
            or next(iter(self.checklist.values())).event != achievement_codes.EVENT_COMPLETED
        ):
            raise ValueError("완료 기록 전용 업적은 직접 보상 없는 일회 일반 이벤트 완료여야 합니다.")
        if self.cp == 0 and self.sp == 0 and not self.skills and not self.completionRecordOnly:
            raise ValueError("업적에는 포인트 또는 스킬 보상이 필요합니다.")
        if len(set(self.skills)) != len(self.skills):
            raise ValueError("업적 스킬 보상 ID가 중복되었습니다.")
        if any(key not in skills() for key in self.skills):
            raise ValueError("업적 보상에 미등록 스킬이 있습니다.")
        return self


class Catalog(StrictModel):
    version: int
    achievements: Annotated[dict[AchievementCatalogIdentifier, Achievement], Field(min_length=1)]

    @model_validator(mode="after")
    def supported(self):
        if self.version != 1:
            raise ValueError("지원하지 않는 업적 테이블 버전입니다.")
        return self


def load_catalog(path=PATH):
    try:
        return Catalog.model_validate(read_catalog(path))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ValueError(f"업적 YAML 로딩 실패: {path}: {exc}") from exc


CATALOG = load_catalog()
