"""승인된 게임 원장과 소비자 파일을 검증해 변경 불가 배포본으로 묶는다."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile, ZipInfo

from app.config_documents import read_managed_yaml_document
from app.map_asset_source import MAP_ASSET_LOCK_PATH, MAP_LOCK_NAME, BACKEND_REPOSITORY_ROOT
from app.game_ledger import load_game_ledger
from app.story_release import STORY_PATH, load_release, unique_object

ROOT = Path(__file__).resolve().parents[1]
LEGACY_STORY_PATH = "story/garam-main.json"
EXTRAS = ("config/community-map.yaml", "config/community-world.yaml",
          "config/community-encounter.yaml", STORY_PATH, "deploy/initial-player.json", "deploy/world-series.json", MAP_LOCK_NAME)


def approved_ledger(root):
    approved = json.loads((root / "deploy/game-ledger.json").read_bytes(), object_pairs_hook=unique_object)
    ledger = root / "ledger"
    paths = list(ledger.rglob("*"))
    if ledger.is_symlink() or any(p.is_symlink() for p in paths):
        raise ValueError("원장 링크를 사용할 수 없습니다.")
    actual = {p.relative_to(root).as_posix() for p in paths if p.is_file()}
    # 편집 DB의 YAML 스냅샷에는 실행본이 없다. 전체 발행은 collect에서 실행본을 필수로 읽는다.
    actual.discard(STORY_PATH)
    if actual != set(approved):
        raise ValueError("발행 대상 원장 목록이 다릅니다.")
    for name, identifier in approved.items():
        if not name.endswith(".yaml") or read_managed_yaml_document(root / name)[0] != identifier:
            raise ValueError(f"원장 관리 ID 불일치 {name}")
    load_game_ledger(ledger)
    return approved


def release_source(name: str) -> Path:
    """검수 중에는 설정 지문과 전투가 같은 잠금을 읽는다."""
    if name == MAP_LOCK_NAME and MAP_ASSET_LOCK_PATH.parent != BACKEND_REPOSITORY_ROOT:
        return MAP_ASSET_LOCK_PATH
    return ROOT / name


def collect():
    names = sorted([*approved_ledger(ROOT), *EXTRAS, "deploy/game-ledger.json"])
    files = {}
    for name in names:
        path = release_source(name)
        if path.is_symlink() or path.resolve() != path:
            raise ValueError(f"배포 경로 링크 {name}")
        files[name] = path.read_bytes()
    approved = approved_ledger(ROOT)
    if set(files) != set(approved) | set(EXTRAS) | {"deploy/game-ledger.json"}:
        raise ValueError("검사 도중 원장 목록이 변경되었습니다.")
    load_release(ROOT / STORY_PATH)
    from app.game_config import load_world
    load_world()
    if any(release_source(name).read_bytes() != data for name, data in files.items()):
        raise ValueError("검사 도중 배포 파일이 변경되었습니다.")
    return files


def fingerprint(files):
    entries = {key: sha256(data).hexdigest() for key, data in files.items()}
    return sha256(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def legacy_story_layout(files: dict[str, bytes]) -> dict[str, bytes]:
    """구버전 지문 비교에만 이전 경로를 쓴다. 파일 본문은 변경하지 않는다."""
    if LEGACY_STORY_PATH in files:
        raise ValueError("스토리 실행본의 이전 경로가 중복되었습니다.")
    previous = files.copy()
    previous[LEGACY_STORY_PATH] = previous.pop(STORY_PATH)
    return previous


def matches_baseline(files: dict[str, bytes], baseline: str) -> bool:
    """편집 DB의 기준본을 바꾸지 않고 경로만 달라진 이전 배포본까지 대조한다."""
    if fingerprint(files) == baseline:
        return True
    return STORY_PATH in files and fingerprint(legacy_story_layout(files)) == baseline


def catalog_hash(entries):
    body = json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(body.encode()).hexdigest()


def read_catalog(db, *, lock=False):
    query = "SELECT source_hash,entries FROM content.development_catalogs WHERE ledger_name='ledger'"
    row = db.execute(query + (" FOR UPDATE" if lock else "")).fetchone()
    if not row or catalog_hash(row["entries"]) != row["source_hash"]:
        raise ValueError("편집 DB 원장 카탈로그를 검증할 수 없습니다.")
    return row


def approved_documents(db, files, entries):
    approved = json.loads(files["deploy/game-ledger.json"], object_pairs_hook=unique_object)
    keys = [key.removeprefix("ledger/") for key in approved]
    source = db.execute("""SELECT d.path,d.source_hash,d.body
        FROM content.development_documents d JOIN content.development_catalogs c
          ON d.ledger_name=c.ledger_name AND d.source_hash=(c.entries -> d.path ->> 1)
        WHERE d.ledger_name='ledger' AND d.path=ANY(%s)""", (keys,))
    documents = {}
    for record in source:
        key = "ledger/" + record["path"]
        digest = sha256(record["body"]).hexdigest()
        if (entries.get(record["path"]) != [approved[key], digest]
                or record["source_hash"] != digest or key in documents):
            raise ValueError(f"DB 발행본 불일치 {key}")
        documents[key] = record["body"]
    if documents.keys() != approved.keys():
        raise ValueError("DB 발행 문서 누락")
    return documents


def verify_source(db, files):
    """편집 DB에서 공개 대상으로 승인된 본문만 대조한다."""
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    documents = approved_documents(db, files, read_catalog(db)["entries"])
    for key, body in documents.items():
        if files[key] != body:
            raise ValueError(f"DB 발행본 불일치 {key}")
    return len(documents)


def publish(files, directory):
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / (fingerprint(files) + ".zip")
    with NamedTemporaryFile(dir=directory) as temp:
        with ZipFile(temp, "w") as archive:
            for key, data in sorted(files.items()):
                archive.writestr(ZipInfo(key), data)
        temp.flush()
        try:
            output.hardlink_to(temp.name)
        except FileExistsError:
            pass
        if output.is_symlink() or output.read_bytes() != Path(temp.name).read_bytes():
            raise ValueError("기존 배포본과 충돌합니다.")
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--check-db", action="store_true")
    args = parser.parse_args()
    files = collect()
    print(f"실행 파일 {len(files)}개 / {fingerprint(files)}")
    if args.check_db:
        from app.db import connect
        with connect() as db:
            print(f"편집 DB와 원장 {verify_source(db, files)}개 일치")
    if args.publish:
        print(publish(files, ROOT / ".local/releases"))
