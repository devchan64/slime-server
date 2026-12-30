"""일회용 DB에서만 실행하는 게임 원장 이관 검사."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from psycopg.types.json import Jsonb

from app.content_editor import edit, flush, initialize, locked
from app.content_release import catalog_hash
from app.db import connect


class EditorTests(TestCase):
    def test_service_disabled(self):
        with connect() as db, patch.dict(os.environ, APP_ENV="service"), self.assertRaisesRegex(ValueError, "로컬"):
            initialize(db, {})

    def test_cutover(self):
        with connect() as admin:
            admin.autocommit = True
            admin.execute("CREATE DATABASE editor_test")
        name = "ledger/sample.yaml"
        body = b"managementId: config.sample\ndata: {count: 1}\n"
        changed = body.replace(b"1", b"2")
        previous = sha256(body).hexdigest()
        approved = {name: "config.sample"}
        files = {name: body, "deploy/game-ledger.json": json.dumps(approved).encode()}
        entries = {"sample.yaml": ["config.sample", previous], "other.yaml": ["config.other", previous]}
        with patch.dict(os.environ, DB_NAME="editor_test"), connect() as db, TemporaryDirectory() as folder:
            with db.transaction():
                db.execute("""CREATE SCHEMA content;
                    CREATE TABLE content.development_catalogs(ledger_name text PRIMARY KEY,source_hash text,entries jsonb);
                    CREATE TABLE content.development_documents(ledger_name text,path text,source_hash text,body bytea,
                        PRIMARY KEY(ledger_name,path,source_hash))""")
                db.execute("INSERT INTO content.development_catalogs VALUES ('ledger',%s,%s)",
                           (catalog_hash(entries), Jsonb(entries)))
                db.execute("INSERT INTO content.development_documents VALUES ('ledger','sample.yaml',%s,%s)",
                           (previous, body))
            # 이전 경로로 초기화된 편집 DB도 같은 실행본으로 편집과 종료 발행을 이어간다.
            story = b'{"storyId":"sample"}'
            initialize(db, files | {"story/garam-main.json": story})
            files["ledger/story/garam-main.json"] = story
            with self.assertRaisesRegex(ValueError, "외부 변경"):
                flush(db, files | {"ledger/story/garam-main.json": b"changed"}, Path(folder))
            with self.assertRaises(ValueError):
                edit(db, files, name, b"invalid", 0, previous, uuid4())
            with self.assertRaises(ValueError):
                edit(db, files, "ledger/other.yaml", changed, 0, previous, uuid4())
            request = uuid4()
            for _ in range(2):
                self.assertEqual(edit(db, files, name, changed, 0, previous, request), 1)
            for key in (request, uuid4()):
                with self.assertRaises(ValueError):
                    edit(db, files, name, body, 0, previous, key)
            with self.assertRaises(ValueError):
                flush(db, files | {name: changed}, Path(folder))
            with db.transaction():
                catalog, state = locked(db, files)
                self.assertIsNone(state["published"])
                self.assertEqual(catalog["other.yaml"], entries["other.yaml"])
            target = flush(db, files, Path(folder))
            with ZipFile(target) as archive:
                self.assertEqual(set(archive.namelist()), set(files))
                self.assertEqual(archive.read(name), changed)
            with connect() as reopened:
                self.assertEqual(flush(reopened, files, Path(folder)), target)
                self.assertEqual(locked(reopened, files)[1]["published"], target.stem)

    def test_world_staff_registration(self):
        """이전 발행본을 보존하며 장비 등록과 발행 재시도를 분리한다."""
        from app import world_staff_editor as editor
        from app.config_documents import UniqueMappingYamlLoader
        import yaml

        with connect() as admin:
            admin.autocommit = True
            admin.execute("CREATE DATABASE staff_editor_test")
        staff = dict(name="연습용 스태프", englishName="Training staff", description="훈련용",
                     slot="main_hand", category="staff", version=1, weightG=500, maxDurability=20,
                     referencePriceP=0, statBonus=dict(attackFlat=0, defenseFlat=0))
        documents = {
            editor.INDEX: ("config.equipment.index", dict(includes=dict(items={}), version=1)),
            editor.STORY_ITEMS: ("config.equipment.trace", {}),
        }
        approved = {path: value[0] for path, value in documents.items()}
        files = {path: yaml.safe_dump(dict(managementId=mid, data=data)).encode()
                 for path, (mid, data) in documents.items()}
        files["deploy/game-ledger.json"] = json.dumps(approved).encode()
        with patch.dict(os.environ, DB_NAME="staff_editor_test"), connect() as db, TemporaryDirectory() as root:
            folder = Path(root)
            with db.transaction():
                db.execute("""CREATE SCHEMA content;
                    CREATE TABLE content.development_catalogs(ledger_name text PRIMARY KEY,source_hash text,entries jsonb);
                    CREATE TABLE content.development_documents(ledger_name text,path text,source_hash text,body bytea,
                        PRIMARY KEY(ledger_name,path,source_hash))""")
                entries = {}
                for name, mid in approved.items():
                    path = name.removeprefix("ledger/")
                    digest = sha256(files[name]).hexdigest()
                    entries[path] = [mid, digest]
                    db.execute("INSERT INTO content.development_documents VALUES ('ledger',%s,%s,%s)",
                               (path,digest,files[name]))
                db.execute("INSERT INTO content.development_catalogs VALUES ('ledger',%s,%s)",
                           (catalog_hash(entries), Jsonb(entries)))
            initialize(db, files)
            baseline = flush(db, files, folder)
            plan = editor.plan(db, folder, editor.Proposal(staff=staff))
            order = editor.Registration(**plan, requestId=uuid4())
            with self.assertRaises(ValueError):
                editor.register(db, folder, order.model_copy(update=dict(revision=1)))
            with self.assertRaises(ValueError):
                editor.register(db, folder, order.model_copy(update=dict(staff=dict(staff, weightG=501))))
            with patch.object(editor, "flush", side_effect=OSError), self.assertRaises(OSError):
                editor.register(db, folder, order)
            saved = editor.register(db, folder, order)
            self.assertEqual(saved, editor.register(db, folder, order))
            self.assertEqual(saved["revision"], 1)
            with self.assertRaises(ValueError):
                editor.register(db, folder, order.model_copy(update=dict(requestId=uuid4())))
            with self.assertRaises(ValueError):
                editor.plan(db, folder, editor.Proposal(staff=staff))
            self.assertEqual(editor.read_release(folder, baseline.stem), files)
            output = editor.read_release(folder, saved["published"])
            self.assertEqual([key for key in files if output[key] != files[key]], [editor.INDEX])
            index = yaml.load(output[editor.INDEX], Loader=UniqueMappingYamlLoader)
            self.assertEqual(index["data"]["worldStarterEquipment"], {"training-staff":staff})
            self.assertEqual(db.execute("SELECT count(*) AS n FROM content.game_editor_receipts").fetchone()["n"], 1)
