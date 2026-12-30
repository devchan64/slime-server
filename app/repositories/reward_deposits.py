"""보상 원장에 기록하고 재시도 시 기존 수령자와 수량을 대조한다."""

from app.domain import reward_recipients
import json
from collections import Counter
from hashlib import sha256
from uuid import uuid4

from psycopg.types.json import Jsonb

from app import rule_codes
from app.account_ownership import account_owner
from app.channel_jobs import database_time
from app.rule_errors import require


def deposit_guild_support_rewards(current_database_connection, current_settlement_record):
    """길드 몫은 계정 보관함과 분리한 전투별 불변 원장에 저장한다."""
    current_guild_materials = {}
    for current_allocation_entry in current_settlement_record.individual_allocations:
        if current_allocation_entry.recipient_kind == reward_recipients.GUILD:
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


def deposit_account_reward(db, source, source_key, materials, *, current_battle_identifier, scope=None, origins=None):
    owner = account_owner(db, source)
    require(
        db.execute("SELECT 1 FROM game.cognito_players WHERE player_id=%s", (owner,)).fetchone(),
        rule_codes.INVALID_REWARD_OWNER,
        "지원 보상 소유자를 확인하세요.",
    )
    content = [source, materials]
    if scope:
        content.extend([scope, origins])
    digest = sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    now = database_time(db)
    db.execute(
        """INSERT INTO game.account_rewards(id,owner_id,source_key,content_hash,materials,stored_at,expires_at,status,reward_scope,raw_origins)
        VALUES (%s,%s,%s,%s,%s,%s,%s,'STORED',%s,%s) ON CONFLICT(source_key) DO NOTHING""",
        (str(uuid4()), owner, source_key, digest, Jsonb(materials), now, now + 7 * 86400,
         Jsonb(scope or {}), Jsonb(origins) if origins is not None else None),
    )
    row = db.execute(
        "SELECT id,owner_id,content_hash FROM game.account_rewards WHERE source_key=%s", (source_key,)
    ).fetchone()
    require(
        row["owner_id"] == owner and row["content_hash"] == digest,
        rule_codes.REWARD_CONFLICT,
        "기존 보상과 일치하지 않습니다.",
    )
    return row["id"]
