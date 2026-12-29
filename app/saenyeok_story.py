"""새녘편은 선택한 면담·바위·결말과 현재 장면만 저장한다. 완료한 선택은 되돌리지 않는다."""
import json
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from app import rule_codes
from app.domain import story_regions
from app.story_engine import runtime
from app.rule_errors import require

from app.character_story import (
    MISMATCH, OPTIONS, REQUEST, REVISION, STAGE, STEP, compatible_progress, initial, project, resolve,
)

RELEASE = Path(__file__).resolve().parents[1] / ".local" / "saenyeok-story.json"
PROGRESS = "saenyeokProgress"


def checkpoint(data, book):
    return data[PROGRESS] if PROGRESS in data else initial(book)


@lru_cache(maxsize=1)
def _load(path, modified):
    return json.loads(path.read_bytes())


def release():
    """공개 샘플에는 비공개 입력이 없어도 된다. 읽기 실패를 진행 초기화로 처리하지 않는다."""
    try:
        return _load(RELEASE, RELEASE.stat().st_mtime_ns)
    except (OSError, ValueError):
        return None


def owns_story(data):
    return runtime.owns_story(data, story_regions.SAENYEOK)


def view(data):
    book = release()
    if not book:
        return None
    try:
        progress = checkpoint(data, book)
        if compatible_progress(book, progress):
            return project(book, progress)
    except (IndexError, KeyError, TypeError, ValueError):
        pass
    return dict(status=MISMATCH, options=[])


def act(data, body):
    """현재 서버가 제시한 행동만 수락한다. 실패하면 기존 진행과 소지품을 보존한다."""
    book = release()
    require(book and owns_story(data), rule_codes.STORY_UNAVAILABLE, "새녘편 실행 입력을 확인하세요.")
    progress = deepcopy(checkpoint(data, book))
    try:
        require(compatible_progress(book, progress), rule_codes.STORY_CHANGED, "저장한 대본 버전을 확인하세요.")
        step = project(book, progress)
    except (IndexError, KeyError, TypeError, ValueError):
        require(False, rule_codes.STORY_CHANGED, "새녘편 저장 기록을 확인하세요.")
    runtime.validate_request(step, body)
    options = [option["id"] for option in step[OPTIONS]]
    require(body.action in options, rule_codes.INVALID_ACTION, "현재 장면의 행동을 선택하세요.")
    resolve(book, progress, step[STAGE], options.index(body.action))
    progress[STEP] += 1
    progress[REVISION] = book[REVISION]
    data[PROGRESS] = progress
    return {}


REVIEW_GENERATION = "saenyeokReviewGeneration"


def session_allowed(data, session, garam):
    """검수 선택은 해당 세션 세대에 한정한다. 정상 플레이는 본편 완료 기록을 확인한다."""
    from app.application.costumes import unlocks_character_stories

    generation = data.get(REVIEW_GENERATION)
    if generation is not None and generation == session.get("generation"):
        return True
    return bool(unlocks_character_stories(garam))
