"""분리 편집 DB의 발행 ZIP을 기준으로 신규 몬스터의 연관 원장을 함께 등록한다."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID, uuid5
from zipfile import ZipFile

from psycopg.types.json import Jsonb

from app.content_editor import catalog, flush, snapshot
from app.content_release import catalog_hash, fingerprint
from app.db import connect
from app.map_asset_source import MAP_ASSET_LOCK_PATH
from app.monster_registration import APPROVAL_PATH, LEDGER_DIRECTORY, prepare_registration

REVISION = "revision"
BASELINE = "baseline"
CATALOG = "catalog"
PUBLISHED = "published"
REQUEST = "request"
TARGET = "editor_target"
SPECIES = "species"
FIELD = "field"
CHANGES = "changes"
ENTRIES = "entries"
SOURCE_HASH = "source_hash"
LEDGER_PREFIX = LEDGER_DIRECTORY + "/"
EMPTY_HASH = sha256(b"").hexdigest()
ZIP_SUFFIX = ".zip"


def registration_package(folder: Path, candidate: Path, request: dict):
    """기존 발행본만 입력으로 삼아 별도 체크아웃의 스토리와 설정을 포함하지 않는다."""
    baseline = request[BASELINE]
    if len(baseline) != 64 or any(c not in "0123456789abcdef" for c in baseline):
        raise ValueError("발행 지문 형식 오류")
    with ZipFile(folder / (baseline + ZIP_SUFFIX)) as archive:
        files = {key: archive.read(key) for key in archive.namelist()}
    if fingerprint(files) != baseline or request[PUBLISHED] != baseline:
        raise ValueError("기존 편집 발행본 불일치")
    changes = prepare_registration(files, candidate, request[SPECIES], request[FIELD])
    hashes = {name: dict(previous=sha256(files[name]).hexdigest() if name in files else None,
                         proposed=sha256(body).hexdigest()) for name, body in changes.items()}
    if hashes != request[CHANGES] or fingerprint(files | changes) != request[TARGET]:
        raise ValueError("등록 요청과 후보가 다릅니다.")
    return files, changes


def register_monster(db, request: dict, files: dict, changes: dict) -> int:
    """카탈로그와 모든 문서 영수증을 한 번에 반영한다. 발행 실패 시 같은 요청으로 재시도한다."""
    return register_documents(db, request, files, changes)


def validate_profile_changes(files):
    """편집 DB를 잠그기 전에 후보 발행본에서 미달 지식과 액션 출처를 검사한다."""
    from app.learning_policy import KNOWLEDGE_PATH

    if KNOWLEDGE_PATH in files:
        from app.item_catalog import load_catalog
        from app.monster_profiles import load_profiles

        load_profiles(files, load_catalog(files))


def register_documents(db, request: dict, files: dict, changes: dict, *, retired: frozenset[str] = frozenset()) -> int:
    """검증된 변경 묶음을 등록한다. 배포 색인과 맵 잠금은 영수증과 ZIP에만 포함한다."""
    revision = request[REVISION]
    target = files | changes
    # 폐기 시 기존 본문과 영수증은 보존하고 현재 카탈로그와 발행본에서만 제외한다.
    if retired:
        approved = json.loads(files[APPROVAL_PATH])
        if retired & changes.keys() or not retired <= approved.keys():
            raise ValueError("폐기할 원장 경로를 확인하세요.")
        for name in retired:
            del target[name]
            del approved[name]
        if json.loads(target[APPROVAL_PATH]) != approved:
            raise ValueError("폐기 대상과 승인 목록이 다릅니다.")
    validate_profile_changes(target)
    identifiers = json.loads(target[APPROVAL_PATH])
    receipts = [(uuid5(UUID(request[REQUEST]), name), revision, name,
                 sha256(files[name]).hexdigest() if name in files else EMPTY_HASH, sha256(body).hexdigest())
                for name, body in changes.items()]
    receipts.extend((uuid5(UUID(request[REQUEST]), name), revision, name, sha256(files[name]).hexdigest(), EMPTY_HASH)
                    for name in sorted(retired))
    with db.transaction():
        row = catalog(db)
        entries = row[ENTRIES]
        state = db.execute("SELECT * FROM content.game_editor_state WHERE singleton FOR UPDATE").fetchone()
        if not state or state[CATALOG] != row[SOURCE_HASH]:
            raise ValueError("편집 카탈로그 충돌")
        saved = db.execute("""SELECT request_id,base_revision,path,old_hash,new_hash
            FROM content.game_editor_receipts WHERE request_id=ANY(%s)""",
                           ([entry[0] for entry in receipts],)).fetchall()
        if saved:
            if ({tuple(item.values()) for item in saved} != set(receipts)
                    or state[REVISION] != revision + 1 or state[BASELINE] != fingerprint(target)
                    or snapshot(db, entries, target) != target):
                raise ValueError("기존 등록 요청과 충돌합니다.")
            return revision + 1
        if any(state[key] != request[key] for key in (REVISION, BASELINE, PUBLISHED, CATALOG)):
            raise ValueError("등록 기준이 변경되었습니다.")
        if snapshot(db, entries, files) != files:
            raise ValueError("미발행 편집이 있습니다.")
        for _, _, name, _, digest in receipts:
            if name in (APPROVAL_PATH, MAP_ASSET_LOCK_PATH.name):
                continue
            path = name.removeprefix(LEDGER_PREFIX)
            if name in retired:
                del entries[path]
                continue
            if name not in files and path in entries:
                raise ValueError(f"편집 DB에 이미 등록된 경로 {name}")
            db.execute("""INSERT INTO content.development_documents(ledger_name,path,source_hash,body)
                VALUES ('ledger',%s,%s,%s) ON CONFLICT DO NOTHING""", (path, digest, changes[name]))
            entries[path] = [identifiers[name], digest]
        generation = catalog_hash(entries)
        db.execute("""UPDATE content.development_catalogs SET entries=%s,source_hash=%s
                      WHERE ledger_name='ledger'""", (Jsonb(entries), generation))
        if snapshot(db, entries, target) != target:
            raise ValueError("등록 결과 검증 실패")
        with db.cursor() as cursor:
            cursor.executemany("""INSERT INTO content.game_editor_receipts
                (request_id,base_revision,path,old_hash,new_hash) VALUES (%s,%s,%s,%s,%s)""", receipts)
        db.execute("""UPDATE content.game_editor_state SET revision=revision+1,catalog=%s,
                      baseline=%s,published=NULL WHERE singleton""", (generation, fingerprint(target)))
    return revision + 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("request", type=Path)
    parser.add_argument("digest")
    args = parser.parse_args()
    raw = args.request.read_bytes()
    if sha256(raw).hexdigest() != args.digest:
        raise ValueError("요청 파일 지문 불일치")
    request = json.loads(raw)
    files, changes = registration_package(args.folder, args.candidate, request)
    with connect() as db:
        print(register_monster(db, request, files, changes))
        print(flush(db, files | changes, args.folder))


if __name__ == "__main__":
    main()
