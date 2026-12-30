"""전투 참가자 사본을 기준으로 분배하고 계정·길드 원장을 함께 기록한다."""

from collections import Counter
from secrets import randbelow

from app.battle_settlement_random import SUPPORT, settlement_draw
from app import rule_codes
from app.domain import reward_recipients
from app.postgres_game_party_reward_distribution import (
    AcquiredMaterialReward,
    RewardParticipant,
    create_reward_snapshot,
)
from app.postgres_game_party_reward_ledger import (
    deposit_supporter_rewards,
    store_reward_settlement,
)
from app.postgres_game_party_reward_report import build_party_reward_report
from app.repositories.reward_deposits import deposit_guild_support_rewards
from app.rule_errors import require
from app.domain import game_states, world_channels, world_drops


def reward_snapshot(battle, loans):
    from app.loan_formation import source_kind

    pid = battle["participants"][0]
    leader = RewardParticipant(participant_id=pid, recipient_kind=reward_recipients.ACCOUNT, recipient_id=pid)
    others = []
    for loan in loans:
        guild = source_kind(loan) == game_states.LOAN_GUILD
        others.append(
            RewardParticipant(
                participant_id=game_states.LOAN_UNIT_PREFIX + loan["id"],
                recipient_kind=reward_recipients.GUILD if guild else reward_recipients.ACCOUNT,
                recipient_id=loan["snapshot"]["guildSource"]["guildId"]
                if guild
                else loan["source_player_id"],
            )
        )
    return create_reward_snapshot(battle["id"], leader, tuple(others))


def distribute(db, player, battle, result):
    pid = battle["participants"][0]
    ids = [
        unit["id"].removeprefix(game_states.LOAN_UNIT_PREFIX)
        for unit in battle["units"]
        if unit["side"] == game_states.ALLY_SIDE
        and unit["id"].startswith(game_states.LOAN_UNIT_PREFIX)
    ]
    if not ids:
        return
    loans = db.execute(
        """SELECT * FROM game.player_loans WHERE id=ANY(%s) AND borrower_account_id=%s
        AND health_state->>'battleId'=%s ORDER BY id FOR UPDATE""",
        (ids, pid, battle["id"]),
    ).fetchall()
    require(len(loans) == len(ids), rule_codes.INVALID_BATTLE, "대여 계약과 전투를 확인하세요.")
    plan = reward_snapshot(battle, loans)
    # 이전 공개 서버의 진행 중 전투는 저장된 배정표가 없다.
    require(
        battle.get("partyRewardSnapshot", plan.model_dump(mode="json")) == plan.model_dump(mode="json"),
        rule_codes.INVALID_BATTLE,
        "대여 보상 귀속이 변경되었습니다.",
    )
    items = result["materials"]
    acquired = tuple(
        AcquiredMaterialReward(
            acquisition_id="retained:" + m["materialId"], material_id=m["materialId"], quantity=m["quantity"]
        )
        for m in sorted(items, key=lambda m: m["materialId"])
    )
    draw = settlement_draw(battle, SUPPORT, randbelow)
    settlement = store_reward_settlement(db, plan, acquired, sample_random_index=draw)
    deposit_guild_support_rewards(db, settlement)
    origins = {}
    scope = None
    if world_drops.FINISHES in battle:
        recipients = {}
        for allocation in settlement.individual_allocations:
            entries = recipients.setdefault(allocation.material_id, [])
            require(allocation.item_sequence == len(entries)+1, rule_codes.INVALID_BATTLE, "분배 순번을 확인하세요.")
            entries.append(allocation.participant_id)
        battle[world_drops.RECIPIENTS] = recipients
        scope = world_channels.scope(player["data"])
        for loan in loans:
            source = loan["source_player_id"]
            supporter = game_states.LOAN_UNIT_PREFIX + loan["id"]
            origins[source] = world_drops.support_origins(battle, supporter)
    deposit_supporter_rewards(db, settlement, scope=scope, origins=origins)
    mine = Counter(a.material_id for a in settlement.individual_allocations if a.participant_id == pid)
    result["materials"] = [dict(materialId=k, quantity=v) for k, v in sorted(mine.items())]
    result["rewardDistribution"] = build_party_reward_report(battle, settlement, items)
