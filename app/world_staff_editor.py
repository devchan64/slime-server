"""독립 편집 DB의 발행본에 오픈월드 지급 장비 한 항목만 추가한다."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from uuid import UUID
from zipfile import ZipFile

import yaml
from pydantic import BaseModel, ConfigDict, Field

from app.application.world_equipment import STAFF, CRAFT, checked_staff
from app.config_documents import UniqueMappingYamlLoader
from app.content_editor import catalog, flush, snapshot
from app.content_release import fingerprint
from app.db import connect
from app.item_catalog import EQUIPMENT_INDEX, LEDGER_DATA, TRACE_STARTER, TRACE_STARTER_PATH, WORLD_STARTER
from app.monster_editor import BASELINE, CATALOG, PUBLISHED, REQUEST, REVISION, ZIP_SUFFIX, register_documents

PLAN = "plan"
REGISTER = "register"
INDEX = "ledger/items/" + EQUIPMENT_INDEX
STORY_ITEMS = "ledger/items/" + TRACE_STARTER_PATH
INCLUDES = "includes"
ITEMS = "items"
DIGEST = r"^[0-9a-f]{64}$"
STAFF_FIELDS = {"name", "description", "englishName", "slot", "category", "version", "weightG",
                "maxDurability", "referencePriceP", "statBonus"}
BONUS = "statBonus"
BONUS_FIELDS = {"attackFlat", "defenseFlat"}


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    staff: dict


class Registration(Proposal):
    requestId: UUID
    revision: int = Field(ge=0)
    baseline: str = Field(pattern=DIGEST)
    catalog: str = Field(pattern=DIGEST)
    previous: str = Field(pattern=DIGEST)
    proposed: str = Field(pattern=DIGEST)


def read_release(folder, digest):
    if not isinstance(digest, str) or not re.fullmatch(DIGEST, digest):
        raise ValueError("발행 지문 형식 오류")
    path = folder / (digest + ZIP_SUFFIX)
    if not path.is_file() or path.is_symlink():
        raise ValueError("기준 발행본을 확인하세요.")
    with ZipFile(path) as archive:
        files = {key: archive.read(key) for key in archive.namelist()}
        if len(files) != len(archive.namelist()) or fingerprint(files) != digest:
            raise ValueError("기준 발행본 지문 불일치")
    return files


def proposed_index(files, staff):
    """기존 제작품과 스토리 지급품을 유지한다. 같은 ID를 덮어쓰지 않는다."""
    document = yaml.load(files[INDEX], Loader=UniqueMappingYamlLoader)
    data = document[LEDGER_DATA]
    group = data.setdefault(WORLD_STARTER, {})
    if not isinstance(group, dict) or STAFF in group:
        raise ValueError("기존 지급 장비를 덮어쓸 수 없습니다.")
    if (set(staff) != STAFF_FIELDS or not isinstance(staff[BONUS], dict)
            or set(staff[BONUS]) != BONUS_FIELDS):
        raise ValueError("지급 장비 필드를 확인하세요.")
    group[STAFF] = staff
    trace = yaml.load(files[STORY_ITEMS], Loader=UniqueMappingYamlLoader)[LEDGER_DATA]
    checked_staff({WORLD_STARTER: group, CRAFT: data[INCLUDES][ITEMS], TRACE_STARTER: trace})
    return yaml.safe_dump(document, allow_unicode=True, sort_keys=False).encode()


def plan(db, folder, proposal):
    with db.transaction():
        row = catalog(db)
        state = db.execute("SELECT * FROM content.game_editor_state WHERE singleton FOR UPDATE").fetchone()
        if not state or state[PUBLISHED] != state[BASELINE] or state[CATALOG] != row["source_hash"]:
            raise ValueError("미발행 편집 또는 카탈로그 충돌")
        files = read_release(folder, state[BASELINE])
        if snapshot(db, row["entries"], files) != files:
            raise ValueError("발행본과 DB가 다릅니다.")
        body = proposed_index(files, proposal.staff)
        return dict(staff=proposal.staff, revision=state[REVISION], baseline=state[BASELINE],
                    catalog=state[CATALOG], previous=sha256(files[INDEX]).hexdigest(),
                    proposed=sha256(body).hexdigest())


def register(db, folder, order):
    """같은 요청을 재전송하면 저장 영수증을 확인한 뒤 미완료 발행을 재시도한다."""
    files = read_release(folder, order.baseline)
    body = proposed_index(files, order.staff)
    if (sha256(files[INDEX]).hexdigest(), sha256(body).hexdigest()) != (order.previous, order.proposed):
        raise ValueError("등록 계획과 본문 지문 불일치")
    request = {REQUEST: str(order.requestId), BASELINE: order.baseline, PUBLISHED: order.baseline,
               CATALOG: order.catalog, REVISION: order.revision}
    changes = {INDEX: body}
    revision = register_documents(db, request, files, changes)
    output = flush(db, files | changes, folder)
    return dict(requestId=str(order.requestId), revision=revision, published=output.stem, proposed=order.proposed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("action", choices=(PLAN, REGISTER))
    args = parser.parse_args()
    try:
        model, operation = (Proposal, plan) if args.action == PLAN else (Registration, register)
        payload = model.model_validate_json(sys.stdin.buffer.read())
        with connect() as db:
            result = operation(db, args.folder, payload)
        print(json.dumps(result, ensure_ascii=False))
    except ValueError as error:
        parser.exit(2, str(error) + "\n")


if __name__ == "__main__":
    main()
