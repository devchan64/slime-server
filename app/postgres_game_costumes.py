"""스토리 완료 자격과 전용 월드의 계정 의상."""

from fastapi import APIRouter, Depends

from app.application import wardrobe
from app.application.costumes import access as access
from app.application.costumes import allowed as allowed
from app.application.costumes import equip as equip
from app.application.costumes import public as public
from app.application.costumes import receive as receive
from app.application.sessions import lock_roster
from app.costume_policy import (
    policy as policy,
)
from app.db import connect
from app.postgres_game_players import access_token

router = APIRouter()


@router.get("/v2/players/me/world-series/access")
def world_access(token=Depends(access_token)):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        return access(player)


def listing(token, version):
    with connect() as db:
        _, player, _ = lock_roster(db, token)
        allowed(player)
        rules = policy()[1]
        return dict(
            version=version,
            defaultCostumeId=rules["defaultCostumeId"],
            entries=[dict(costumeId=k, **public(v)) for k, v in rules["costumes"].items()],
        )


@router.get("/v1/costumes")
def costumes(token=Depends(access_token)):
    return listing(token, 1)


@router.get("/v2/costumes")
def costumes_v2(token=Depends(access_token)):
    return listing(token, 2)


@router.get("/v2/players/me/costumes")
def owned(token=Depends(access_token)):
    with connect() as db:
        return wardrobe.owned(db, token)
