"""계정 의상 소유 목록 조회. 연결과 커밋은 호출자가 관리한다."""

from app.account_ownership import account_owner
from app.application.costumes import allowed, public
from app.application.sessions import lock_roster
from app.costume_policy import policy


def owned(db, token):
    _, player, _ = lock_roster(db, token)
    allowed(player)
    rows = db.execute(
        """SELECT costume_id,acquisition FROM game.account_costumes
        WHERE owner_id=%s ORDER BY costume_id""",
        (account_owner(db, player["id"]),),
    )
    return dict(
        playerVersion=player["data"]["version"],
        defaultCostumeId=policy()[1]["defaultCostumeId"],
        entries=[
            dict(
                costumeId=r["costume_id"],
                source=r["acquisition"]["source"],
                acquiredAt=r["acquisition"]["acquiredAt"],
                **public(r["acquisition"]["definitionSnapshot"]),
            )
            for r in rows
            if r["costume_id"] in policy()[1]["costumes"]
        ],
    )
