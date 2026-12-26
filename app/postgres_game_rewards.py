"""대여 전투 재료 분배와 계정별 보관함."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.application import reward_inbox
from app.application.party_rewards import distribute as distribute
from app.application.party_rewards import reward_snapshot as reward_snapshot
from app.application.reward_claims import (
    claim as claim,
)
from app.db import connect
from app.postgres_game_players import access_token
from app.repositories.reward_deposits import (
    deposit_account_reward as deposit_account_reward,
)
from app.repositories.reward_deposits import (
    deposit_guild_support_rewards as deposit_guild_support_rewards,
)

router = APIRouter(prefix="/v1/accounts/me/rewards")


@router.get("")
def rewards(after: UUID | None = Query(None), token=Depends(access_token)):
    with connect() as db:
        return reward_inbox.rewards(db, after, token)


@router.post("/claim-all")
def claim_all(token=Depends(access_token)):
    return claim(token)


@router.post("/{rid}/claim")
def claim_one(rid: UUID, token=Depends(access_token)):
    return claim(token, str(rid))
