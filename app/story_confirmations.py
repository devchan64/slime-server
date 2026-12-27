"""스토리에서 확인한 단서만 저장하고 문구는 현재 발행본에서 읽는다."""

from app import story_codes as codes
from app.domain import achievement_codes
from app.story_continuation import restore_progress

CONFIRMED_RECORDS = "confirmedRecords"
CONFIRM_IDS = "onConfirmRecords"
CHOICE = codes.CHOICE
BATTLE = codes.BATTLE
COMPLETE = codes.COMPLETE
VICTORY = "victory"
RETRY_RESULTS = ("defeat", "escape")
INITIAL_SEASON = achievement_codes.INITIAL_SEASON


def _legacy_path(scene, graph, choices, checkpoint):
    """완료 또는 현재 단계까지 경로가 이어질 때만 이전 단계의 확인을 인정한다."""
    cursor = graph.header["entry"]
    visited = set()
    confirmed = []
    while cursor in graph.steps and cursor not in visited:
        if checkpoint and cursor == checkpoint.step_id:
            return confirmed if len(visited) <= checkpoint.sequence else []
        visited.add(cursor)
        step = graph.steps[cursor]
        if step["op"] == COMPLETE:
            return confirmed if checkpoint is None else []
        confirmed.extend(step.get(CONFIRM_IDS, ()))
        if step["op"] == CHOICE:
            selected = choices.get(f"{scene}/{cursor}")
            cursor = next((row["next"] for row in step["options"] if row["id"] == selected), None)
        elif step["op"] == BATTLE:
            # 패배·도주가 같은 전투에 머무를 때만 이후 진행으로 승리를 증명할 수 있다.
            if any(step.get(result) != cursor for result in RETRY_RESULTS):
                return []
            cursor = step[VICTORY]
        else:
            cursor = step.get("next")
    return []


def confirmed_ids(saved, snapshot):
    """기존 저장본은 조회 시 변경하지 않고 다음 정상 진행에서만 저장한다."""
    if CONFIRMED_RECORDS in saved:
        return saved[CONFIRMED_RECORDS]
    doc, graphs = snapshot
    completed = set(saved.get("completedScenes", ()))
    result = {}
    for scene, source in doc["scenes"].items():
        if not source.get("bindings", {}).get("records"):
            continue
        graph = graphs[scene]
        checkpoint = None
        if scene not in completed:
            if scene != saved.get("sceneId"):
                continue
            try:
                checkpoint = restore_progress(saved, graph, snapshot)
            except (KeyError, TypeError, ValueError):
                continue
        ids = _legacy_path(scene, graph, saved.get("choices", {}), checkpoint)
        if ids:
            result[scene] = list(dict.fromkeys(ids))
    return result


def save_confirmations(saved, snapshot, scene, step):
    records = confirmed_ids(saved, snapshot)
    if ids := step.get(CONFIRM_IDS):
        records[scene] = list(dict.fromkeys([*records.get(scene, ()), *ids]))
    saved[CONFIRMED_RECORDS] = records


def journal_scenes(data, snapshot):
    saved = data.get("garamPlayback")
    if not saved or data.get("achievementSeasonId") != INITIAL_SEASON:
        return []
    sources = snapshot[0]["scenes"]
    groups = []
    for scene, ids in confirmed_ids(saved, snapshot).items():
        source = sources.get(scene, {})
        catalog = source.get("bindings", {}).get("records", {})
        records = []
        for key in dict.fromkeys(ids):
            if key in catalog:
                title, text = catalog[key]
                records.append(dict(id=key, title=title, text=text))
        if records:
            groups.append(dict(sceneId=scene, title=source["script"]["title"], records=records))
    return sorted(groups, key=lambda group: group["sceneId"], reverse=True)
