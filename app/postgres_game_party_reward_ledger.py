"""대여 파티 분배 결과를 전투별로 한 번 확정하는 서버 내부 원장."""

from app.domain import reward_recipients
import json
import time
from secrets import randbelow
from typing import Callable

from psycopg.types.json import Jsonb

from app.postgres_game_party_reward_distribution import (
    AcquiredMaterialReward,
    PartyRewardSettlement,
    PartyRewardSnapshot,
    resolve_reward_settlement,
)


def store_reward_settlement(
    database_connection,
    party_reward_snapshot: PartyRewardSnapshot,
    acquired_material_entries: tuple[AcquiredMaterialReward, ...],
    sample_random_index: Callable[[int], int] = randbelow,
) -> PartyRewardSettlement:
    """호출자의 트랜잭션에서 확정한다. 지급도 같은 트랜잭션에 포함해야 한다."""
    # 아직 원장 행이 없는 첫 요청도 직렬화한다. 해시 충돌은 대기만 늘리고 내용을 섞지 않는다.
    database_connection.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        ("party-reward-settlement:" + party_reward_snapshot.battle_id,),
    )
    saved_settlement_row = database_connection.execute(
        "SELECT result FROM game.party_reward_settlements WHERE battle_id=%s",
        (party_reward_snapshot.battle_id,),
    ).fetchone()
    if saved_settlement_row is not None:
        return resolve_reward_settlement(
            party_reward_snapshot,
            acquired_material_entries,
            json.dumps(saved_settlement_row["result"]),
            sample_random_index,
        )
    if not database_connection.execute(
        "SELECT id FROM game.battles WHERE id=%s", (party_reward_snapshot.battle_id,)
    ).fetchone():
        raise ValueError("분배 원장을 생성할 전투가 존재하지 않습니다.")
    new_settlement_record = resolve_reward_settlement(
        party_reward_snapshot, acquired_material_entries, sample_random_index=sample_random_index
    )
    database_connection.execute(
        """INSERT INTO game.party_reward_settlements (battle_id,result,created_at)
        VALUES (%s,%s,%s)""",
        (party_reward_snapshot.battle_id, Jsonb(new_settlement_record.model_dump(mode="json")), time.time()),
    )
    return new_settlement_record


def deposit_supporter_rewards(
    database_connection, party_settlement_record: PartyRewardSettlement, *, scope=None, origins=None
) -> dict[str, str]:
    """저장된 분배 중 유저 지원자의 몫만 소유 계정 보관함에 입고한다."""
    from collections import Counter
    from hashlib import sha256
    from app.repositories.reward_deposits import deposit_account_reward

    stored_settlement_row = database_connection.execute(
        "SELECT result FROM game.party_reward_settlements WHERE battle_id=%s",
        (party_settlement_record.participant_snapshot.battle_id,),
    ).fetchone()
    if (
        stored_settlement_row is None
        or PartyRewardSettlement.model_validate_json(json.dumps(stored_settlement_row["result"]))
        != party_settlement_record
    ):
        raise ValueError("보관함 입고에는 저장된 원본 분배 정산이 필요합니다.")
    supporter_material_counts = {}
    for individual_allocation_entry in party_settlement_record.individual_allocations:
        if (
            individual_allocation_entry.recipient_kind != reward_recipients.ACCOUNT
            or individual_allocation_entry.participant_id
            == party_settlement_record.participant_snapshot.initiator_participant_id
        ):
            continue
        owner_material_counts = supporter_material_counts.setdefault(
            individual_allocation_entry.recipient_id, Counter()
        )
        owner_material_counts[individual_allocation_entry.material_id] += 1
    owner_reward_receipts = {}
    # 여러 소유자에게 지급하는 동시 정산도 동일 순서로 고유 입고 키를 잠근다.
    for owner_account_identifier in sorted(supporter_material_counts):
        source_key_payload = json.dumps(
            [party_settlement_record.participant_snapshot.battle_id, owner_account_identifier],
            ensure_ascii=True,
            separators=(",", ":"),
        )
        source_reward_identifier = "party-support:" + sha256(source_key_payload.encode()).hexdigest()
        owner_material_entries = [
            dict(materialId=material_identifier_value, quantity=material_quantity_value)
            for material_identifier_value, material_quantity_value in sorted(
                supporter_material_counts[owner_account_identifier].items()
            )
        ]
        owner_reward_receipts[owner_account_identifier] = deposit_account_reward(
            database_connection,
            owner_account_identifier,
            source_reward_identifier,
            owner_material_entries,
            current_battle_identifier=party_settlement_record.participant_snapshot.battle_id,
            scope=scope, origins=origins[owner_account_identifier] if scope else None,
        )
    return owner_reward_receipts
