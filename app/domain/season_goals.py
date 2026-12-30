"""시즌 점수는 서버가 확정한 근거에서 계산한다. 잔액 지급은 정산이 담당한다."""
from enum import StrEnum


class Goal(StrEnum):
    CITIES = "cities"
    SURVEYS = "surveys"
    VICTORIES = "victories"
    GUILD = "guild"


# 길드는 단일 캐릭터의 누적 공적 30점 도달 시에만 근거 한 건을 남긴다.
TARGETS = {
    Goal.CITIES: (3, 20),
    Goal.SURVEYS: (3, 20),
    Goal.VICTORIES: (10, 30),
    Goal.GUILD: (1, 30),
}


def statement(records):
    """한 월드·시즌·계정의 캐릭터별 기록을 원천 ID 기준으로 합친다."""
    sources = {goal: set() for goal in Goal}
    for record in records:
        sources[Goal(record["goal"])].add(record["source_id"])
    goals = {}
    for goal, (required, points) in TARGETS.items():
        count = len(sources[goal])
        goals[goal] = dict(count=count, required=required, points=points if count >= required else 0)
    return dict(goals=goals, total=sum(item["points"] for item in goals.values()))
