"""대여 전투 재료 분배와 계정별 보관함."""

from collections import Counter
from hashlib import sha256
import json
from secrets import randbelow
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, Query
from psycopg.types.json import Jsonb

from app.account_ownership import account_owner
from app.channel_jobs import database_time
from app.db import connect
from app.postgres_game_inventory import catalog
from app.postgres_game_party import save_player
from app.postgres_game_players import access_token, lock_roster
from app.postgres_game_party_reward_distribution import (
    AcquiredMaterialReward,
    RewardParticipant,
    create_reward_snapshot,
)
from app.postgres_game_party_reward_ledger import store_reward_settlement, deposit_supporter_rewards
from app.postgres_game_party_reward_report import build_party_reward_report
from app.rule_errors import require

router = APIRouter(prefix="/v1/accounts/me/rewards")


def deposit_guild_support_rewards(current_database_connection, current_settlement_record):
    """길드 몫은 계정 보관함과 분리한 전투별 불변 원장에 저장한다."""
    current_guild_materials = {}
    for current_allocation_entry in current_settlement_record.individual_allocations:
        if current_allocation_entry.recipient_kind == "guild":
            current_material_counts = current_guild_materials.setdefault(
                current_allocation_entry.recipient_id, Counter()
            )
            current_material_counts[current_allocation_entry.material_id] += 1
    for current_guild_identifier, current_material_counts in sorted(current_guild_materials.items()):
        current_material_entries = [
            dict(materialId=current_material_identifier, quantity=current_material_quantity)
            for current_material_identifier, current_material_quantity in sorted(
                current_material_counts.items()
            )
        ]
        current_saved_record = current_database_connection.execute(
            """INSERT INTO game.guild_support_rewards(battle_id,guild_id,materials)
            VALUES (%s,%s,%s) ON CONFLICT(battle_id,guild_id) DO NOTHING RETURNING materials""",
            (
                current_settlement_record.participant_snapshot.battle_id,
                current_guild_identifier,
                Jsonb(current_material_entries),
            ),
        ).fetchone()
        if current_saved_record is None:
            current_saved_record = current_database_connection.execute(
                "SELECT materials FROM game.guild_support_rewards WHERE battle_id=%s AND guild_id=%s",
                (current_settlement_record.participant_snapshot.battle_id, current_guild_identifier),
            ).fetchone()
        if current_saved_record["materials"] != current_material_entries:
            raise ValueError("기존 길드 보상 원장과 재정산 수량이 다릅니다.")


def deposit_account_reward(db, source, source_key, materials, *, current_battle_identifier):
    owner = account_owner(db, source)
    require(
        db.execute("SELECT 1 FROM game.cognito_players WHERE player_id=%s", (owner,)).fetchone(),
        "INVALID_REWARD_OWNER",
        "지원 보상 소유자를 확인하세요.",
    )
    digest = sha256(json.dumps([source, materials], sort_keys=True).encode()).hexdigest()
    now = database_time(db)
    db.execute(
        """INSERT INTO game.account_rewards(id,owner_id,source_key,content_hash,materials,stored_at,expires_at,status)
        VALUES (%s,%s,%s,%s,%s,%s,%s,'STORED') ON CONFLICT(source_key) DO NOTHING""",
        (str(uuid4()), owner, source_key, digest, Jsonb(materials), now, now + 7 * 86400),
    )
    row = db.execute(
        "SELECT id,owner_id,content_hash FROM game.account_rewards WHERE source_key=%s", (source_key,)
    ).fetchone()
    require(
        row["owner_id"] == owner and row["content_hash"] == digest,
        "REWARD_CONFLICT",
        "기존 보상과 일치하지 않습니다.",
    )
    return row["id"]


def reward_snapshot(battle, loans):
    from app.postgres_game_guild import source_kind

    pid = battle["participants"][0]
    leader = RewardParticipant(participant_id=pid, recipient_kind="account", recipient_id=pid)
    others = []
    for loan in loans:
        guild = source_kind(loan) == "GUILD"
        others.append(
            RewardParticipant(
                participant_id="loan:" + loan["id"],
                recipient_kind="guild" if guild else "account",
                recipient_id=loan["snapshot"]["guildSource"]["guildId"]
                if guild
                else loan["source_player_id"],
            )
        )
    return create_reward_snapshot(battle["id"], leader, tuple(others))


def distribute(db, battle, result):
    pid = battle["participants"][0]
    ids = [u["id"][5:] for u in battle["units"] if u["side"] == "ally" and u["id"].startswith("loan:")]
    if not ids:
        return
    loans = db.execute(
        """SELECT * FROM game.player_loans WHERE id=ANY(%s) AND borrower_account_id=%s
        AND health_state->>'battleId'=%s ORDER BY id FOR UPDATE""",
        (ids, pid, battle["id"]),
    ).fetchall()
    require(len(loans) == len(ids), "INVALID_BATTLE", "대여 계약과 전투를 확인하세요.")
    plan = reward_snapshot(battle, loans)
    # 이전 공개 서버의 진행 중 전투는 저장된 배정표가 없다.
    require(
        battle.get("partyRewardSnapshot", plan.model_dump(mode="json")) == plan.model_dump(mode="json"),
        "INVALID_BATTLE",
        "대여 보상 귀속이 변경되었습니다.",
    )
    items = result["materials"]
    acquired = tuple(
        AcquiredMaterialReward(
            acquisition_id="retained:" + m["materialId"], material_id=m["materialId"], quantity=m["quantity"]
        )
        for m in sorted(items, key=lambda m: m["materialId"])
    )
    settlement = store_reward_settlement(db, plan, acquired, sample_random_index=randbelow)
    deposit_guild_support_rewards(db, settlement)
    deposit_supporter_rewards(db, settlement)
    mine = Counter(a.material_id for a in settlement.individual_allocations if a.participant_id == pid)
    result["materials"] = [dict(materialId=k, quantity=v) for k, v in sorted(mine.items())]
    result["rewardDistribution"] = build_party_reward_report(battle, settlement, items)


@router.get("")
def rewards(after: UUID | None = Query(None), token=Depends(access_token)):
    with connect() as db:
        session, _, _ = lock_roster(db, token)
        owner = session["user_id"]
        now = database_time(db)
        lower = (0, "")
        if after:
            cursor = db.execute(
                "SELECT stored_at FROM game.account_rewards WHERE owner_id=%s AND id=%s", (owner, str(after))
            ).fetchone()
            require(cursor, "ACCOUNT_REWARD_NOT_FOUND", "보상을 찾을 수 없습니다.", 404)
            lower = (cursor["stored_at"], str(after))
        rows = db.execute(
            """SELECT id,materials,stored_at,expires_at FROM game.account_rewards
            WHERE owner_id=%s AND status='STORED' AND expires_at>%s AND (stored_at,id)>(%s,%s)
            ORDER BY stored_at,id LIMIT 101""",
            (owner, now, *lower),
        ).fetchall()
        entries = []
        for row in rows[:100]:
            for item in row["materials"]:
                key = item["materialId"]
                spec = catalog()["materials"].get(key, {})
                item["nameTranslations"] = dict(ko=spec.get("name", key), en=spec.get("englishName", key))
            entries.append(
                dict(
                    id=row["id"],
                    storedAt=row["stored_at"],
                    expiresAt=row["expires_at"],
                    materials=row["materials"],
                )
            )
        return dict(serverTime=now, entries=entries, nextCursor=rows[99]["id"] if len(rows) > 100 else None)


def claim(token, rid=None):
    with connect() as db:
        session, p, _ = lock_roster(db, token)
        require(not p["active"], "PLAYER_BUSY", "기존 세션을 종료하세요.")
        owner = session["user_id"]
        now = database_time(db)
        if rid:
            rows = db.execute(
                "SELECT * FROM game.account_rewards WHERE id=%s AND owner_id=%s FOR UPDATE", (rid, owner)
            ).fetchall()
            require(rows, "ACCOUNT_REWARD_NOT_FOUND", "보상을 찾을 수 없습니다.", 404)
            row = rows[0]
            if row["status"] == "CLAIMED":
                return dict(id=rid, status="CLAIMED", claimedAt=row["claimed_at"])
            require(
                row["status"] == "STORED" and row["expires_at"] > now,
                "ACCOUNT_REWARD_EXPIRED",
                "보관 기한이 지났습니다.",
            )
        else:
            rows = db.execute(
                """SELECT * FROM game.account_rewards WHERE owner_id=%s AND status='STORED'
                AND expires_at>%s ORDER BY id FOR UPDATE""",
                (owner, now),
            ).fetchall()
        totals = Counter()
        for row in rows:
            for item in row["materials"]:
                totals[item["materialId"]] += item["quantity"]
        if rows:
            bag = p["data"].setdefault("materials", {})
            for key, value in totals.items():
                bag[key] = bag.get(key, 0) + value
            db.execute(
                "UPDATE game.account_rewards SET status='CLAIMED',materials=NULL,claimed_at=%s WHERE id=ANY(%s)",
                (now, [r["id"] for r in rows]),
            )
            save_player(db, p)
        if rid:
            return dict(id=rid, status="CLAIMED", claimedAt=now)
        return dict(
            claimedCount=len(rows),
            materials=[dict(materialId=k, quantity=v) for k, v in sorted(totals.items())],
        )


@router.post("/claim-all")
def claim_all(token=Depends(access_token)):
    return claim(token)


@router.post("/{rid}/claim")
def claim_one(rid: UUID, token=Depends(access_token)):
    return claim(token, str(rid))
