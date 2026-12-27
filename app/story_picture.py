"""발행된 에피소드 원장의 삽화 한 점만 게임 실행본에 반영한다."""
import argparse
import fcntl
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from app.story_live import PICTURE_ALT, validate_alt
from app.story_release import RELEASE, SERVER_ROOT, load_release, read_image, story_root, unique_object


ADOPTED_VERSION = "main"
ADOPTED_SUFFIX = f"-{ADOPTED_VERSION}"


def one(rows, name):
    matches = list(rows)
    if len(matches) != 1:
        raise ValueError(f"{name} 등록은 한 건이어야 합니다 ({len(matches)}건)")
    return matches[0]


def update(doc, target, palette, locks, catalog):
    """기존 공개 장면의 동일 관리 번호에만 채택본을 연결한다."""
    if not target.endswith(ADOPTED_SUFFIX):
        raise ValueError("채택본 ID는 -main으로 끝나야 합니다")
    base = target.removesuffix(ADOPTED_SUFFIX)
    mid = "image.backend.story." + base
    entry = one((v for v in palette["data"]["images"].values()
                 if v["managementId"] == mid), "삽화")
    if entry["version"] != ADOPTED_VERSION:
        raise ValueError("미채택 삽화입니다")
    path, digest = locks["data"][f"{mid}@{ADOPTED_VERSION}"]
    row = one((v for v in catalog["registrations"]
               if v["managementId"] == mid and v["version"] == ADOPTED_VERSION), "에셋")
    if (row["path"], row["sha256"]) != (path, digest) or Path(path).name != target + ".webp":
        raise ValueError("소비자 잠금과 에셋 등록 불일치")
    assets = doc["assets"]
    old = one((key for key in assets if key.rpartition("-")[0] == base), "실행본")
    current = assets[old]
    new = {"path": path, "sha256": digest}
    if old == target and current == new:
        return []
    if old == target:
        valid = current["sha256"] in entry.get("previousSha256", [])
    else:
        valid = entry.get("replacedRequests", {}).get(old) == current["sha256"]
    if not valid:
        raise ValueError("실행본의 기존 해시가 교체 이력과 다릅니다")
    uses = []
    for scene_id, scene in doc["scenes"].items():
        for name, pic in scene.get("pictures", {}).items():
            if pic["asset"] == old:
                pic["asset"] = target
                uses.append((scene_id, name))
    if not uses:
        raise ValueError("공개 장면에 연결되지 않은 삽화입니다")
    doc["assets"] = {target if k == old else k: new if k == old else v for k, v in assets.items()}
    return uses


def update_alt(doc: dict, target: str, alt: str) -> list[tuple[str, str]]:
    """같은 삽화를 여러 장면에서 쓰면 설명을 일괄 덮어쓰지 않는다."""
    validate_alt(alt)
    scene_id, name, picture = one(
        ((scene_id, name, picture) for scene_id, scene in doc["scenes"].items()
         for name, picture in scene.get("pictures", {}).items() if picture["asset"] == target),
        "대체 설명 대상")
    if picture[PICTURE_ALT] == alt:
        return []
    picture[PICTURE_ALT] = alt
    return [(scene_id, name)]


def publish(target, palette, locks, catalog, root, apply=False, release=RELEASE, *, alt=None):
    # 검증 중인 후보 파일은 승인 목록 검사가 순회하는 ledger 밖에 둔다.
    staging_parent = SERVER_ROOT if release == RELEASE else release.parent
    with TemporaryDirectory(dir=staging_parent) as temp:
        original = release.read_bytes()
        doc = json.loads(original, object_pairs_hook=unique_object)
        sources = (palette, locks, catalog)
        inputs = [p.read_bytes() for p in sources]
        uses = update(doc, target, *(yaml.load(raw, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
                                     for raw in inputs))
        if alt is not None:
            changed = update_alt(doc, target, alt)
            uses = uses or changed
        candidate = Path(temp) / release.name
        candidate.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        checked, _ = load_release(candidate)
        read_image(checked, target, root)
        if apply and uses:
            with release.open("rb") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX)
                if release.read_bytes() != original or inputs != [p.read_bytes() for p in sources]:
                    raise ValueError("검증 중 입력 변경. 다시 확인하세요")
                candidate.chmod(release.stat().st_mode & 0o777)
                os.replace(candidate, release)
        return uses, checked["assets"][target]["sha256"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="채택된 삽화 ID (…-main)")
    for name in ("palette", "locks", "catalog"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--assets", type=Path, default=story_root())
    parser.add_argument("--alt", help="한 곳에 연결된 장면 삽화의 새 대체 설명")
    parser.add_argument("--apply", action="store_true", help="검증 후 실행본 교체")
    args = parser.parse_args()
    try:
        uses, digest = publish(args.target, args.palette, args.locks, args.catalog, args.assets, args.apply, alt=args.alt)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, yaml.YAMLError) as exc:
        parser.error(str(exc))
    status = "반영 완료" if args.apply else "변경 예정"
    print(status if uses else "이미 반영됨", args.target, digest)
    for scene, picture in uses:
        print(scene, picture)


if __name__ == "__main__":
    main()
