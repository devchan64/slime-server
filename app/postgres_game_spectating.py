"""같은 채널의 개인 전투 관전. 관전자에게는 공개 위치와 외형만 전달한다."""

from fastapi import APIRouter, Depends

from app.application.spectating import Room as Room
from app.application.spectating import Watch as Watch
from app.application.spectating import active_room as active_room
from app.application.spectating import change as change
from app.application.spectating import room_messages as room_messages
from app.spectator_view import matches as matches
from app.spectator_view import public_actions as public_actions
from app.spectator_view import public_result as public_result
from app.spectator_view import public_view as public_view
from app.spectator_view import spectator_state as spectator_state


def routes(access_token):
    router = APIRouter(prefix="/v1/game/spectating")

    @router.post("/join")
    def join(body: Watch, token=Depends(access_token)):
        return change(token, body)

    @router.post("/leave")
    def leave(body: Room, token=Depends(access_token)):
        return change(token, body)

    return router
