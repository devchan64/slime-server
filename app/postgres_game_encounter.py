"""필드 조우와 전투 명령을 플레이어·채널·전투 순서로 잠그고 정산한다."""

from app.domain import game_states
from app.application.encounters import (
    execute as execute,
)
from app.application.battle_turn import (
    save_world as save_world,
    engage as engage,
    aggro as aggro,
    grant_result as grant_result,
    settle as settle,
    perform as perform,
    persist_battle as persist_battle,
    stop_auto as stop_auto,
    toggle_auto as toggle_auto,
    respawn as respawn,
    recover_defeated as recover_defeated,
)
from app.application.player_events import (
    publish as publish,
)
from app.battle_commands import (
    Command as Command,
    Ready as Ready,
    Reserve as Reserve,
    Cell as Cell,
    Pattern as Pattern,
    Loadout as Loadout,
    Action as Action,
    Battle as Battle,
    SkillLoadout as SkillLoadout,
)

from fastapi import APIRouter, Depends, Request

from app.postgres_game_players import access_token

router = APIRouter()


@router.post("/v1/game/encounters/ready")
def ready(body: Ready, request: Request, token=Depends(access_token)):
    return execute(body, request.app.state.fields, token, game_states.COMMAND_READY)


@router.post("/v1/game/encounters/cancel")
def cancel(body: Ready, request: Request, token=Depends(access_token)):
    return execute(body, request.app.state.fields, token, game_states.COMMAND_CANCEL)


@router.post("/v1/game/encounters/reserve")
def reserve(body: Reserve, request: Request, token=Depends(access_token)):
    return execute(body, request.app.state.fields, token, game_states.COMMAND_RESERVE)


@router.post("/v2/players/me/automatic-pattern")
@router.post("/v1/game/battle/automatic-pattern")
def automatic_pattern(body: Pattern, request: Request, token=Depends(access_token)):
    return execute(body, request.app.state.fields, token, game_states.COMMAND_PATTERN)


@router.post("/v1/game/battle/loadout")
def loadout(body: Loadout, request: Request, token=Depends(access_token)):
    return execute(body, request.app.state.fields, token, game_states.COMMAND_LOADOUT)


@router.post("/v1/game/battle/commands")
def battle_command(body: Battle, request: Request, token=Depends(access_token)):
    return execute(body, request.app.state.fields, token, game_states.COMMAND_BATTLE)


@router.post("/v2/players/me/skill-loadout")
def skill_loadout(body: SkillLoadout, request: Request, token=Depends(access_token)):
    command = Loadout(requestId=body.requestId, expectedVersion=body.expectedVersion, skillIds=body.skills, actionIds=body.actionIds)
    return execute(command, request.app.state.fields, token, game_states.COMMAND_LOADOUT)
