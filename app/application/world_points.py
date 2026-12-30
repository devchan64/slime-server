"""스토리 진행은 오픈월드 시작 잔고에만 반영한다."""
from app.domain import achievement_codes, story_regions
from app.rule_errors import RuleError

BASE = 3
STORY = story_regions.WORLD_SOURCE
POINTS = "worldStartingPoints"
STORIES = (achievement_codes.INITIAL_SEASON, *story_regions.EXTRA_STORIES)
GARAM_ENDS = (69, 252, 413)
CP, SP = "cp", "sp"


def points(completed=0, total=0, *, garam=False):
    """별도 편성이 없는 대본은 실제 선택 경로의 장면 수를 삼등분한다."""
    if not total or not 0 <= completed <= total:
        return dict(cp=BASE, sp=BASE)
    ends = GARAM_ENDS if garam and total == GARAM_ENDS[-1] else ((total+2)//3, (2*total+2)//3, total)
    early, middle, end = (int(completed >= boundary) for boundary in ends)
    return dict(cp=BASE+early+end, sp=BASE+middle+end)


def extra_points(data, season):
    from app import character_story, field_story, trace_story

    if data.get(story_regions.STORY_ID) != season:
        return points()
    try:
        if season == story_regions.TRACE:
            record = trace_story.achievement_progress(data)
            return points(record["completed"], record["total"])
        progress = data.get(field_story.PROGRESS, {}).get(season)
        if progress:
            book = field_story.release(season)
            if character_story.compatible_progress(book, progress):
                _, _, _, total = character_story.current(book, progress)
                return points(progress[character_story.INDEX], total)
    except (KeyError, ValueError, IndexError, TypeError, OSError, RuleError):
        # 대본이나 저장본을 대조할 수 없어도 기본 시작은 허용한다.
        return points()
    return points()
