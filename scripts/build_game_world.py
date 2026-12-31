"""검증한 맵과 가람편 공개 장면의 참조 파일만 임시 빌드 입력으로 복사한다."""
import argparse
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import yaml

from app.map_asset_source import MAP_DIRECTORY, validate_map_asset_sources
from app.story_release import PORTRAIT_VERSION, load_release, portraits, verify_assets

ROOT = Path(__file__).resolve().parents[1]
STAGING = ROOT / ".local"
PORTRAIT_INDEX = Path("ledger/catalog/story-a-c.yaml")
BUILD = ("docker", "build", "--target", "postgres-world", "--build-context")
CONTEXT = "world-input"
TAG = "--tag"
PATH = "path"
REGISTRATIONS = "registrations"


def stage_world(source: Path, output: Path) -> None:
    """출력은 비어 있는 전용 임시 디렉터리다. 원본 등록부와 미채택 파일은 포함하지 않는다."""
    document, _ = load_release()
    verify_assets(document, source)
    paths = validate_map_asset_sources(source / MAP_DIRECTORY)
    faces = portraits(source)
    paths.update(record[PATH] for record in faces.values())
    paths.update(record[PATH] for record in document["assets"].values())
    for relative in sorted(paths):
        original = source / relative
        if not original.resolve().is_relative_to(source) or ".." in Path(relative).parts or Path(relative).is_absolute():
            raise ValueError("에셋 루트 밖의 파일은 배포할 수 없습니다.")
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, target)
    # 실행 시 portraits()가 읽는 최소 색인만 재구성한다.
    index = output / PORTRAIT_INDEX
    index.parent.mkdir(parents=True, exist_ok=True)
    records = [dict(face, version=PORTRAIT_VERSION) for face in faces.values()]
    index.write_text(yaml.safe_dump({REGISTRATIONS: records}), encoding="utf-8")
    verify_assets(document, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    parser.add_argument("tag")
    args = parser.parse_args()
    STAGING.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=STAGING) as directory:
        stage_world(args.assets.resolve(), Path(directory))
        subprocess.run([*BUILD, f"{CONTEXT}={directory}", TAG, args.tag, "."], cwd=ROOT, check=True)
