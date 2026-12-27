"""편집 서비스에서 승인한 조우 수치와 동선만 로컬 게임 실행본으로 동기화한다."""
import argparse
import fcntl
import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from app.story_journey import encounter_for_step
from app.story_release import RELEASE, load_release, unique_object

POWER = "recommendedPower"
OPPONENTS = "opponents"
STATS = "combatStats"
NUMBERS = ("hp", "attack", "defense")
SCENES = "scenes"
BINDINGS = "bindings"
BATTLE = "battle"
ENCOUNTERS = "encounters"
AFTER = "after"
BEFORE = "before"
REGISTERED = "story.dialogue.ko"
POSITION = "position"
POSITIONS = "positions"
ENCOUNTER_POINTS = ("encounterPosition", "returnPosition")
AXES = ("column", "row")


def update_values(raw, before, after):
    """호환 보정이 필요한 옛 실행본에서도 승인된 차이만 옮긴다."""
    def copy_number(source, target, dest, key):
        if source[key] != target[key]:
            if type(target[key]) is not int or target[key] < 0 or dest[key] != source[key]:
                raise ValueError(f"수치 변경 충돌 {key}")
            dest[key] = target[key]

    copy_number(before, after, raw, POWER)
    for point in ENCOUNTER_POINTS:
        if before.get(point) != after.get(point):
            for axis in AXES:
                copy_number(before[point], after[point], raw[point], axis)
    for src, dst, unit in zip(before[OPPONENTS], after[OPPONENTS], raw[OPPONENTS], strict=True):
        for key in NUMBERS:
            copy_number(src[STATS], dst[STATS], unit[STATS], key)


def sync_position(bindings, published, row):
    """동일한 맵 안의 목표 좌표만 옮긴다. 이미 적용된 목표는 다시 쓰지 않는다."""
    key = row[POSITION]
    current = bindings[POSITIONS][key]
    expected = published[POSITIONS][key]
    if expected != row[AFTER]:
        raise ValueError(f"{key} 발행 위치와 승인안이 다릅니다.")
    if current == expected:
        return False
    if current != row[BEFORE]:
        raise ValueError(f"{key} 기존 위치 충돌")
    moved = dict(current)
    for axis in AXES:
        value = expected[axis]
        if type(value) is not int or value < 0:
            raise ValueError(f"{key} 좌표 오류")
        moved[axis] = value
    if moved != expected:
        raise ValueError(f"{key} 좌표 외 변경")
    bindings[POSITIONS][key] = moved
    return True


def sync_encounters(document, registered, proposals):
    """대사·삽화·전장과 진행 그래프는 보존한다. 일부만 적용된 경우 발행을 거절한다."""
    changes = []
    for row in proposals:
        scene = row["scene"]
        bindings = document[SCENES][scene][BINDINGS]
        if POSITION in row:
            if sync_position(bindings, registered[scene][BINDINGS], row):
                changes.append((scene, row[POSITION]))
            continue
        key = row["step"]
        def find_step(scenes):
            step, = [s for s in scenes[scene]["script"]["steps"] if s["id"] == key and s["op"] == BATTLE]
            return step
        step = find_step(document[SCENES])
        entry = step["encounter"]
        if find_step(registered)["encounter"] != entry:
            raise ValueError(f"{scene} 편집판과 조우 ID가 다릅니다.")
        after = registered[scene][BINDINGS][ENCOUNTERS][entry]
        if after != row[AFTER]:
            raise ValueError(f"{scene} 발행 수치와 승인안이 다릅니다.")
        current = encounter_for_step(bindings, step)
        if current == after:
            continue
        if current != row[BEFORE]:
            raise ValueError(f"{scene} 기존 실행 수치 충돌")
        update_values(bindings[ENCOUNTERS][entry], row[BEFORE], after)
        if encounter_for_step(bindings, step) != after:
            raise ValueError(f"{scene} 서버 적용값 불일치")
        changes.append((scene, key))
    if changes and len(changes) != len(proposals):
        raise ValueError("일부 조우가 이미 반영되어 있습니다.")
    return changes


def publish_balance(source, expected_hash, plan, apply=False, release=RELEASE):
    raw = source.read_bytes()
    if sha256(raw).hexdigest() != expected_hash:
        raise ValueError("편집판 지문 불일치")
    published = yaml.load(raw, Loader=yaml.CSafeLoader)
    payload = plan.read_bytes()
    meta = published["data"]["regularScenario"]["balanceEdit"]
    if published["managementId"] != REGISTERED or sha256(payload).hexdigest() != meta["planHash"]:
        raise ValueError("발행판과 조정안 불일치")
    with release.open("rb") as stream, TemporaryDirectory(dir=release.parent.parent.parent) as temp:
        fcntl.flock(stream, fcntl.LOCK_EX)
        original = stream.read()
        doc = json.loads(original, object_pairs_hook=unique_object)
        changes = sync_encounters(doc, published["data"][SCENES], json.loads(payload)["proposals"])
        candidate = Path(temp) / release.name
        candidate.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        load_release(candidate)
        if apply and changes:
            if release.read_bytes() != original or source.read_bytes() != raw:
                raise ValueError("검증 중 실행본이나 원장이 변경됐습니다.")
            candidate.chmod(release.stat().st_mode & 0o777)
            os.replace(candidate, release)
        return dict(requestId=meta["requestId"], changes=changes, sha256=sha256(release.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("expected_hash")
    parser.add_argument("plan", type=Path)
    parser.add_argument("--apply", action="store_true")
    print(json.dumps(publish_balance(**vars(parser.parse_args()))))
