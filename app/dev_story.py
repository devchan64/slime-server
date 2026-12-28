"""개발 게임 전용 표시 문구. 진행 그래프와 체크포인트에는 편집 내용을 쓰지 않는다."""
import os
from pathlib import Path

LOCAL_STAGES = frozenset(("local", "dev"))
GAME_ENDPOINT = ("127.0.0.1", 15433, "slime_dev", "slime_dev_api")
ENABLED = Path(__file__).resolve().parents[1] / ".local/dev-game/story-enabled"
REGISTERED = "story.dialogue.ko"
LANGUAGE = "ko"
SAY = "say"
CHOICE = "choice"
OPENING = "opening"
READ_STEP = """
SELECT body->'script'->>'title' AS title, step,
       body->'bindings'->'narration'->(%s::text) AS turns
FROM dev_story.scenes
CROSS JOIN LATERAL jsonb_array_elements(body->'script'->'steps') AS step
WHERE management_id=%s AND scene_id=%s AND language=%s AND step->>'id'=%s
"""
READ_PREVIEWS = """
SELECT scene_id, body->'script'->>'title' AS title,
       step->>'id' AS step_id, step->>'op' AS op,
       step->>'text' AS text, step->>'objective' AS objective
FROM dev_story.scenes
CROSS JOIN LATERAL jsonb_array_elements(body->'script'->'steps') AS step
WHERE management_id=%s AND language=%s AND scene_id<>%s
"""


def _copy_enabled(db):
    if db is None or os.getenv("APP_ENV") not in LOCAL_STAGES:
        return False
    info = db.info
    return (info.host, info.port, info.dbname, info.user) == GAME_ENDPOINT and ENABLED.is_file()


def preview_copies(db):
    """검수 메뉴는 한 번의 조회로 게임과 동일한 장면·단계·명령에 해당하는 문구만 찾는다."""
    if not _copy_enabled(db):
        return {}
    rows = db.execute(READ_PREVIEWS, (REGISTERED, LANGUAGE, OPENING)).fetchall()
    return {(row["scene_id"], row["step_id"], row["op"]): row for row in rows}


def current_copy(db, scene, step_id, op):
    """개발 환경에서 동일한 화면과 명령만 매칭한다. 다른 실행 환경은 DB를 조회하지 않는다."""
    if scene == OPENING or not _copy_enabled(db):
        return None
    row = db.execute(READ_STEP, (step_id, REGISTERED, scene, LANGUAGE, step_id)).fetchone()
    if row and row["step"]["op"] == op:
        return row
    return None


def apply_copy(view, original_turns, row):
    """표시할 내용만 교체한다. 선택지의 ID와 순서는 게임에서 승인한 값을 유지한다."""
    if row is None:
        return original_turns
    step = row["step"]
    if row["title"]:
        view["title"] = row["title"]
    if step["op"] == SAY:
        view.update(actor=step["actor"], text=step["text"])
    elif step["op"] == CHOICE:
        labels = {item["id"]: item["label"] for item in step["options"]}
        for option in view.get("options", ()):
            option["label"] = labels.get(option["id"], option["label"])
    for field in ("objective", "label", "finishLabel"):
        if field in view and field in step:
            view[field] = step[field]
    turns = row["turns"]
    if isinstance(turns, str):
        return [dict(actor="지문", text=turns)]
    return turns or []
