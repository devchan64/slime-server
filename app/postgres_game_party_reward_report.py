"""분배 원장에서 계정 식별자를 제외한 전투 리포트를 구성한다."""

from app.domain import reward_recipients
from collections import Counter
from copy import deepcopy


def build_party_reward_report(finished_battle_state, party_settlement_record, retained_material_entries):
    reward_snapshot_record = party_settlement_record.participant_snapshot
    battle_unit_lookup = {
        battle_unit_record["id"]: battle_unit_record for battle_unit_record in finished_battle_state["units"]
    }
    public_participant_lookup = {}
    for participant_index_value, reward_participant_entry in enumerate(reward_snapshot_record.participants):
        participant_identifier_value = reward_participant_entry.participant_id
        public_participant_lookup[participant_identifier_value] = dict(
            id=f"participant-{participant_index_value + 1}",
            name=battle_unit_lookup[participant_identifier_value]["name"],
            role="initiator"
            if participant_identifier_value == reward_snapshot_record.initiator_participant_id
            else "supporter",
            isMine=participant_identifier_value == reward_snapshot_record.initiator_participant_id,
            **({"recipientKind": reward_recipients.GUILD} if reward_participant_entry.recipient_kind == reward_recipients.GUILD else {}),
        )
    report_material_entries = []
    for retained_material_entry in retained_material_entries:
        matching_allocation_entries = [
            individual_allocation_entry
            for individual_allocation_entry in party_settlement_record.individual_allocations
            if individual_allocation_entry.material_id == retained_material_entry["materialId"]
        ]
        participant_quantity_counts = Counter(
            individual_allocation_entry.participant_id
            for individual_allocation_entry in matching_allocation_entries
        )
        if len(matching_allocation_entries) != retained_material_entry["quantity"]:
            raise ValueError("리포트 획득 수량과 분배 원장의 수량이 다릅니다.")
        report_material_entries.append(
            dict(
                deepcopy(retained_material_entry),
                mineQuantity=participant_quantity_counts[reward_snapshot_record.initiator_participant_id],
                recipients=[
                    dict(
                        public_participant_lookup[participant_identifier_value],
                        quantity=participant_quantity_value,
                    )
                    for participant_identifier_value, participant_quantity_value in participant_quantity_counts.items()
                ],
                allocations=[
                    dict(
                        itemSequence=individual_allocation_entry.item_sequence,
                        diceFace=individual_allocation_entry.dice_face,
                        recipientId=public_participant_lookup[individual_allocation_entry.participant_id][
                            "id"
                        ],
                    )
                    for individual_allocation_entry in matching_allocation_entries
                ],
            )
        )
    return dict(materials=report_material_entries)
