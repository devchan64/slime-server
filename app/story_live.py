"""장면 진행 정보가 그대로인 삽화 교체만 실행 중에 수용한다."""
import logging
import re
from copy import deepcopy
from threading import Lock
from time import monotonic

from app.story_release import RELEASE, load_release, read_image, story_root

PICTURE_ALT = "alt"
PICTURE_VERSION = re.compile(r"-(main|v[0-9]+)$")

logger = logging.getLogger(__name__)


def validate_alt(text: str) -> None:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("삽화 대체 설명은 비어 있지 않은 문자열이어야 합니다.")


def story_structure(doc: dict) -> dict:
    """장면 삽화의 버전과 설명만 제외한다. 오프닝 직접 참조와 진행 정보는 비교한다."""
    result = deepcopy(doc)
    assets = result["assets"]
    for scene in result["scenes"].values():
        for picture in scene.get("pictures", {}).values():
            validate_alt(picture.pop(PICTURE_ALT, None))
            assets.pop(picture["asset"], None)
            picture["asset"] = PICTURE_VERSION.sub("", picture["asset"])
    return result


class LiveRelease:
    def __init__(self, path=RELEASE):
        self.path = path
        self.lock = Lock()
        self.version = self.current = None
        self.retry_at = 0

    def __call__(self):
        with self.lock:
            if self.current and monotonic() < self.retry_at:
                return self.current
            try:
                stat = self.path.stat()
                version = (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
                if version != self.version:
                    candidate = load_release(self.path)
                    if self.current:
                        before, after = self.current[0], candidate[0]
                        if story_structure(before) != story_structure(after):
                            raise ValueError("삽화 외 장면 변경은 실행 중 반영할 수 없습니다")
                        for key, record in after["assets"].items():
                            if before["assets"].get(key) != record:
                                read_image(after, key, story_root())
                    self.current = candidate
                    self.version = version
            except Exception:
                if self.current is None:
                    raise
                logger.exception("스토리 실행본 갱신 실패. 직전 실행본을 유지합니다")
                self.retry_at = monotonic() + 5
            return self.current
