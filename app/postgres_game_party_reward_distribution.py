"""대여 파티의 참가 스냅샷과 개별 재료 10면 분배 계약."""

from app.domain import reward_recipients
from collections import Counter
from secrets import randbelow
from typing import Annotated, Callable

from pydantic import BaseModel, ConfigDict, Field, model_validator

DISTRIBUTION_RULE_VERSION = 1
DISTRIBUTION_DICE_FACES = 10
PARTY_PARTICIPANT_LIMIT = 4
IdentifierValue = Annotated[str, Field(min_length=1, pattern=r"^\S+$")]


class RewardParticipant(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    participant_id: IdentifierValue
    recipient_kind: reward_recipients.RecipientKind
    recipient_id: IdentifierValue


class PartyRewardSnapshot(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    rule_version: int = DISTRIBUTION_RULE_VERSION
    battle_id: IdentifierValue
    initiator_participant_id: IdentifierValue
    participants: tuple[RewardParticipant, ...]
    face_participant_ids: tuple[IdentifierValue, ...]

    @model_validator(mode="after")
    def validate_reward_snapshot(self):
        if self.rule_version != DISTRIBUTION_RULE_VERSION:
            raise ValueError("지원하지 않는 파티 분배 규칙 버전입니다.")
        participant_identifier_list = [
            party_participant_entry.participant_id for party_participant_entry in self.participants
        ]
        if not 1 <= len(participant_identifier_list) <= PARTY_PARTICIPANT_LIMIT:
            raise ValueError("분배 참가자는 진행자를 포함하여 1~4명이어야 합니다.")
        if len(set(participant_identifier_list)) != len(participant_identifier_list):
            raise ValueError("분배 참가자 ID가 중복되었습니다.")
        if self.initiator_participant_id not in participant_identifier_list:
            raise ValueError("진행자가 분배 참가자에 없습니다.")
        initiator_participant_entry = next(
            party_participant_entry
            for party_participant_entry in self.participants
            if party_participant_entry.participant_id == self.initiator_participant_id
        )
        if initiator_participant_entry.recipient_kind != reward_recipients.ACCOUNT:
            raise ValueError("진행자 보상은 계정에 귀속되어야 합니다.")
        expected_face_counts = Counter(
            {participant_identifier_value: 1 for participant_identifier_value in participant_identifier_list}
        )
        expected_face_counts[self.initiator_participant_id] = (
            DISTRIBUTION_DICE_FACES - len(participant_identifier_list) + 1
        )
        if Counter(self.face_participant_ids) != expected_face_counts:
            raise ValueError("눈금 배정은 지원자마다 1개, 나머지는 진행자여야 합니다.")
        return self


class AcquiredMaterialReward(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    acquisition_id: IdentifierValue
    material_id: IdentifierValue
    quantity: Annotated[int, Field(ge=1)]


class IndividualRewardAllocation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    acquisition_id: IdentifierValue
    material_id: IdentifierValue
    item_sequence: Annotated[int, Field(ge=1)]
    dice_face: Annotated[int, Field(ge=1, le=10)]
    participant_id: IdentifierValue
    recipient_kind: reward_recipients.RecipientKind
    recipient_id: IdentifierValue


def create_reward_snapshot(
    battle_identifier_value: str,
    initiator_participant_entry: RewardParticipant,
    supporting_participant_entries: tuple[RewardParticipant, ...],
) -> PartyRewardSnapshot:
    """서버의 참가 확정 시 호출하며 이후 모집 목록과 독립적인 배정표를 만든다."""
    sorted_support_entries = tuple(
        sorted(
            supporting_participant_entries,
            key=lambda supporting_participant_entry: supporting_participant_entry.participant_id,
        )
    )
    return PartyRewardSnapshot(
        battle_id=battle_identifier_value,
        initiator_participant_id=initiator_participant_entry.participant_id,
        participants=(initiator_participant_entry,) + sorted_support_entries,
        face_participant_ids=tuple(
            supporting_participant_entry.participant_id
            for supporting_participant_entry in sorted_support_entries
        )
        + (initiator_participant_entry.participant_id,)
        * (DISTRIBUTION_DICE_FACES - len(sorted_support_entries)),
    )


def allocate_material_rewards(
    party_reward_snapshot: PartyRewardSnapshot,
    acquired_material_entries: tuple[AcquiredMaterialReward, ...],
    sample_random_index: Callable[[int], int] = randbelow,
) -> tuple[IndividualRewardAllocation, ...]:
    """획득 성공한 개체마다 한 번 추첨한다. 영속화·재시도는 정산 트랜잭션의 책임이다."""
    acquisition_identifier_list = [
        acquired_material_entry.acquisition_id for acquired_material_entry in acquired_material_entries
    ]
    if len(set(acquisition_identifier_list)) != len(acquisition_identifier_list):
        raise ValueError("재료 획득 ID가 중복되었습니다.")
    participant_entry_lookup = {
        party_participant_entry.participant_id: party_participant_entry
        for party_participant_entry in party_reward_snapshot.participants
    }
    individual_allocation_entries = []
    for acquired_material_entry in acquired_material_entries:
        for material_item_sequence in range(1, acquired_material_entry.quantity + 1):
            sampled_random_index = sample_random_index(DISTRIBUTION_DICE_FACES)
            if (
                type(sampled_random_index) is not int
                or not 0 <= sampled_random_index < DISTRIBUTION_DICE_FACES
            ):
                raise ValueError("분배 난수는 0~9의 정수여야 합니다.")
            recipient_participant_entry = participant_entry_lookup[
                party_reward_snapshot.face_participant_ids[sampled_random_index]
            ]
            individual_allocation_entries.append(
                IndividualRewardAllocation(
                    acquisition_id=acquired_material_entry.acquisition_id,
                    material_id=acquired_material_entry.material_id,
                    item_sequence=material_item_sequence,
                    dice_face=sampled_random_index + 1,
                    participant_id=recipient_participant_entry.participant_id,
                    recipient_kind=recipient_participant_entry.recipient_kind,
                    recipient_id=recipient_participant_entry.recipient_id,
                )
            )
    return tuple(individual_allocation_entries)


class PartyRewardSettlement(BaseModel):
    """저장된 획득·분배 기록의 정합성을 검증한다."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    participant_snapshot: PartyRewardSnapshot
    acquired_materials: tuple[AcquiredMaterialReward, ...]
    individual_allocations: tuple[IndividualRewardAllocation, ...]

    @model_validator(mode="after")
    def validate_settlement_records(self):
        acquisition_entry_lookup = {
            acquired_material_entry.acquisition_id: acquired_material_entry
            for acquired_material_entry in self.acquired_materials
        }
        if len(acquisition_entry_lookup) != len(self.acquired_materials):
            raise ValueError("정산 기록의 획득 ID가 중복되었습니다.")
        participant_entry_lookup = {
            party_participant_entry.participant_id: party_participant_entry
            for party_participant_entry in self.participant_snapshot.participants
        }
        allocation_sequence_sets = {
            acquisition_identifier_value: set() for acquisition_identifier_value in acquisition_entry_lookup
        }
        for individual_allocation_entry in self.individual_allocations:
            acquired_material_entry = acquisition_entry_lookup.get(individual_allocation_entry.acquisition_id)
            if (
                acquired_material_entry is None
                or acquired_material_entry.material_id != individual_allocation_entry.material_id
            ):
                raise ValueError("분배 기록의 획득 또는 재료 ID가 일치하지 않습니다.")
            acquired_sequence_values = allocation_sequence_sets[individual_allocation_entry.acquisition_id]
            if (
                individual_allocation_entry.item_sequence > acquired_material_entry.quantity
                or individual_allocation_entry.item_sequence in acquired_sequence_values
            ):
                raise ValueError("분배 기록의 개체 순번이 중복되거나 범위를 벗어났습니다.")
            acquired_sequence_values.add(individual_allocation_entry.item_sequence)
            expected_participant_identifier = self.participant_snapshot.face_participant_ids[
                individual_allocation_entry.dice_face - 1
            ]
            expected_participant_entry = participant_entry_lookup[expected_participant_identifier]
            if (
                individual_allocation_entry.participant_id != expected_participant_identifier
                or individual_allocation_entry.recipient_kind != expected_participant_entry.recipient_kind
                or individual_allocation_entry.recipient_id != expected_participant_entry.recipient_id
            ):
                raise ValueError("분배 결과의 눈금·참가자·귀속처가 참가 스냅샷과 다릅니다.")
        if any(
            len(allocation_sequence_sets[acquisition_identifier_value]) != acquired_material_entry.quantity
            for acquisition_identifier_value, acquired_material_entry in acquisition_entry_lookup.items()
        ):
            raise ValueError("획득 수량과 개별 분배 기록 수가 다릅니다.")
        return self


def resolve_reward_settlement(
    party_reward_snapshot: PartyRewardSnapshot,
    acquired_material_entries: tuple[AcquiredMaterialReward, ...],
    saved_settlement_json: str | None = None,
    sample_random_index: Callable[[int], int] = randbelow,
) -> PartyRewardSettlement:
    """기존 기록이 있으면 검증 후 반환한다. 호출자는 잠금과 원자적 저장을 보장한다."""
    if saved_settlement_json is not None:
        saved_settlement_record = PartyRewardSettlement.model_validate_json(saved_settlement_json)
        if (
            saved_settlement_record.participant_snapshot != party_reward_snapshot
            or saved_settlement_record.acquired_materials != acquired_material_entries
        ):
            raise ValueError("기존 정산과 참가 스냅샷 또는 획득 목록이 다릅니다.")
        return saved_settlement_record
    return PartyRewardSettlement(
        participant_snapshot=party_reward_snapshot,
        acquired_materials=acquired_material_entries,
        individual_allocations=allocate_material_rewards(
            party_reward_snapshot, acquired_material_entries, sample_random_index
        ),
    )
