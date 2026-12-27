"""분리된 개발용 콘텐츠 DB의 승인 게임 원장 편집과 종료 발행."""
import argparse
import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from psycopg.types.json import Jsonb

from app.content_release import (
    ROOT, approved_documents, approved_ledger, catalog_hash, collect, fingerprint, matches_baseline, publish, read_catalog,
)
from app.db import connect
from app.runtime_options import APP_ENVIRONMENT_KEY, LOCAL_STAGE


INITIALIZE = "initialize"
STATUS = "status"
FLUSH = "flush"
READ = "read"
EDIT = "edit"


def catalog(db):
    if os.getenv(APP_ENVIRONMENT_KEY, LOCAL_STAGE) != LOCAL_STAGE:
        raise ValueError("로컬 개발 환경 전용 편집 도구입니다.")
    if db.execute("SELECT to_regnamespace('game') AS game").fetchone()["game"] is not None:
        raise ValueError("게임 DB와 분리한 편집 DB가 필요합니다.")
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended('content.development.sync',0))")
    return read_catalog(db, lock=True)


def snapshot(db, entries, files, change=None):
    approved = approved_documents(db, files, entries)
    result = files | approved
    if change:
        name, body = change
        if name not in approved:
            raise ValueError("승인되지 않은 편집 경로")
        result[name] = body
    with TemporaryDirectory() as directory:
        root = Path(directory)
        for name in [*approved, "deploy/game-ledger.json"]:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(result[name])
        approved_ledger(root)
    return result


def initialize(db, files):
    with db.transaction():
        row = catalog(db)
        if snapshot(db, row["entries"], files) != files:
            raise ValueError("첫 편집 전 DB와 발행 기준본을 대조하세요.")
        db.execute("""CREATE TABLE content.game_editor_state (
            singleton boolean PRIMARY KEY CHECK(singleton), revision bigint NOT NULL,
            catalog text NOT NULL, baseline text NOT NULL, published text);
            CREATE TABLE content.game_editor_receipts (
            request_id uuid PRIMARY KEY, base_revision bigint NOT NULL, path text NOT NULL,
            old_hash text NOT NULL, new_hash text NOT NULL, edited_at timestamptz NOT NULL DEFAULT now())""")
        db.execute("INSERT INTO content.game_editor_state VALUES(true,0,%s,%s,NULL)",
                   (row["source_hash"], fingerprint(files)))


def locked(db, files):
    row = catalog(db)
    state = db.execute("SELECT * FROM content.game_editor_state WHERE singleton FOR UPDATE").fetchone()
    if not state or state["catalog"] != row["source_hash"] or not matches_baseline(files, state["baseline"]):
        raise ValueError("외부 변경 감지. 기준본과 DB를 대조하세요.")
    return row["entries"], state


def edit(db, files, name, body, revision, previous, request):
    digest = sha256(body).hexdigest()
    with db.transaction():
        entries, state = locked(db, files)
        prior = db.execute("""SELECT base_revision,path,old_hash,new_hash FROM content.game_editor_receipts
                              WHERE request_id=%s""", (request,)).fetchone()
        if prior:
            if prior != dict(base_revision=revision, path=name, old_hash=previous, new_hash=digest):
                raise ValueError("요청 ID 충돌")
            return revision + 1
        path = name.removeprefix("ledger/")
        if revision != state["revision"] or path not in entries or entries[path][1] != previous:
            raise ValueError("기준 리비전 또는 문서 지문 충돌")
        snapshot(db, entries, files, (name, body))
        db.execute("""INSERT INTO content.development_documents(ledger_name,path,source_hash,body)
                      VALUES ('ledger',%s,%s,%s) ON CONFLICT DO NOTHING""", (path, digest, body))
        stored = db.execute("""SELECT body FROM content.development_documents
                 WHERE ledger_name='ledger' AND path=%s AND source_hash=%s""", (path, digest)).fetchone()
        if stored["body"] != body:
            raise ValueError("기존 본문 손상")
        entries[path][1] = digest
        updated = catalog_hash(entries)
        db.execute("""UPDATE content.development_catalogs SET entries=%s,source_hash=%s
                      WHERE ledger_name='ledger'""", (Jsonb(entries), updated))
        db.execute("""INSERT INTO content.game_editor_receipts(request_id,base_revision,path,old_hash,new_hash)
                      VALUES (%s,%s,%s,%s,%s)""", (request, revision, name, previous, digest))
        db.execute("""UPDATE content.game_editor_state SET revision=revision+1,catalog=%s,published=NULL
                      WHERE singleton""", (updated,))
        return revision + 1


def flush(db, files, directory):
    with db.transaction():
        entries, _ = locked(db, files)
        output = publish(snapshot(db, entries, files), directory)
        db.execute("UPDATE content.game_editor_state SET published=%s WHERE singleton", (output.stem,))
        return output


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    for command in (INITIALIZE, STATUS, FLUSH):
        commands.add_parser(command)
    read = commands.add_parser(READ)
    read.add_argument("path")
    read.add_argument("destination", type=Path)
    save = commands.add_parser(EDIT)
    save.add_argument("path")
    save.add_argument("candidate", type=Path)
    save.add_argument("--revision", type=int, required=True)
    save.add_argument("--previous", required=True)
    save.add_argument("--request", type=UUID, required=True)
    args = parser.parse_args()
    files = collect()
    with connect() as db:
        if args.command == INITIALIZE:
            initialize(db, files)
        elif args.command in (READ, STATUS):
            with db.transaction():
                entries, state = locked(db, files)
                names = json.loads(files["deploy/game-ledger.json"])
                if args.command == READ:
                    if args.path not in names:
                        raise ValueError("승인되지 않은 편집 경로")
                    body = approved_documents(db, files, entries)[args.path]
                    with args.destination.open("xb") as candidate:
                        candidate.write(body)
                    print(json.dumps(dict(revision=state["revision"], previous=sha256(body).hexdigest())))
                else:
                    hashes = {k: entries[k.removeprefix("ledger/")][1] for k in names}
                    print(json.dumps(dict(state, hashes=hashes)))
            return
        elif args.command == EDIT:
            print(edit(db, files, args.path, args.candidate.read_bytes(), args.revision,
                       args.previous, args.request))
        print(flush(db, files, ROOT / ".local/editor-releases"))


if __name__ == "__main__":
    main()
