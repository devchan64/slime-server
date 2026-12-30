"""관전자에게 허용된 전투 정보만 투영한다."""
from app.domain.story_regions import WORLD_SOURCE

from app.postgres_game_battle_view import (
    client_field,
    enemy_name_fields,
    story_opponent_appearance,
)
from app.postgres_game_combat import FORMAT
from app.domain.battle_footprint import SIZE_RANK
from app.field_monster_view import MONSTER_TYPE_ID, monster_sprite_fields
from app.domain import game_states
from app.domain.health_precision import read_health_hundredths


def matches(world, battle):
    return battle["mapId"] == world["mapDefinitionId"] and (
        battle.get("storySceneId")
        or any(
            m["state"] == game_states.MONSTER_ENGAGED
            and m["id"] == battle["monsterId"]
            and m.get("battleId") == battle["id"]
            for m in world["monsters"]
        )
    )


def public_actions(actions):
    visible = []
    for action in actions[-50:]:
        entry = {key: action[key] for key in ("actorIndex", "turnId", "action") if key in action}
        if "presentation" in action:
            presentation = action["presentation"]
            entry["presentation"] = {
                key: presentation[key]
                for key in ("sequence", "actorIndex", "targetIndex", "motion", "hitTimes", "outcomes")
                if key in presentation
            }
        visible.append(entry)
    return visible


def public_result(record):
    return dict(
        id=record["id"],
        result=record["result"],
        finalActions=[a for a in public_actions(record.get("finalActions", [])) if "presentation" in a],
    )


def public_view(battle, name, viewer):
    from app.story_companions import display_fields, projected_battle

    battle = projected_battle(battle)
    skills = viewer.get("skills")
    lore = skills.get("monster_lore") if isinstance(skills, dict) else None
    units = []
    for unit in battle["units"]:
        ally = unit["side"] == game_states.ALLY_SIDE
        display = dict(
            side=unit["side"],
            position=unit["position"],
            name=unit.get("name", name) if ally else unit.get("name") or unit.get("appearance", "적"),
        )
        if ally and WORLD_SOURCE in unit:
            display[WORLD_SOURCE] = unit[WORLD_SOURCE]
        if ally and unit.get("storyCompanion"):
            display.update(display_fields(unit))
        if not ally:
            human = unit.get("storyOpponent") or unit.get("appearance") == game_states.HUMAN_APPEARANCE
            if unit.get("storyOpponent"):
                display.update(story_opponent_appearance(unit))
            elif unit.get("appearance"):
                display[MONSTER_TYPE_ID] = unit.get(MONSTER_TYPE_ID) or unit["appearance"]
                if unit.get("sizeClass") in SIZE_RANK:
                    display["sizeClass"] = unit["sizeClass"]
                display["appearance"] = "human" if human else unit["appearance"]
                display.update(monster_sprite_fields(display[MONSTER_TYPE_ID]))
            display.update(enemy_name_fields(unit))
            maximum = unit.get("maxHp")
            if not human and type(lore) is int and lore > 0 and type(maximum) is int and maximum > 0:
                hp = read_health_hundredths(unit)
                display["healthBand"] = "DEFEATED" if hp == 0 else "LOW" if hp <= maximum * 50 else "HIGH"
        units.append(display)
    board = client_field(battle["battlefield"])
    return dict(
        id=battle["id"],
        round=battle["turnId"],
        currentActor=units[battle.get("actorIndex", 0)]["name"],
        currentActorIndex=battle.get("actorIndex", 0),
        units=units,
        actionCount=battle.get("actionCount", 0),
        actions=[
            dict(a, actor=units[a["actorIndex"]]["name"])
            for a in public_actions(battle.get("spectatorActions", []))
        ],
        field={k: board[k] for k in ("columns", "rows", "cells", "elevations") if k in board},
    )


def spectator_state(db, player, world, visible, me):
    data = player["data"]
    watching = data.get("spectatedBattleId") if data.get("mode") == game_states.PLAYER_FIELD else None
    saved = data.get("spectatorResult")
    if (
        not watching
        and data.get("mode") == game_states.PLAYER_FIELD
        and isinstance(saved, dict)
        and saved.get("id")
        and saved.get("result")
    ):
        me["spectatorResult"] = public_result(saved)
    own = data.get("battleId") if data.get("mode") == game_states.PLAYER_IN_BATTLE else None
    result = dict(storyBattles=[], spectating=None, spectatorChatRevision=None)
    for monster in visible:
        monster.pop("spectatableBattleId", None)
    rows = db.execute(
        """SELECT b.id,p.data->>'name' AS name,
        b.data->'spectatorMessages'->-1->>'id' AS revision,
        CASE WHEN b.id=%s THEN b.data - 'spectatorMessages' - 'messages'
             ELSE jsonb_build_object('id',b.id,'channel',b.channel,'mapId',b.data->'mapId',
                    'monsterId',b.data->'monsterId','status',b.data->'status',
                    'participants',b.data->'participants','storySceneId',b.data->'storySceneId')
        END AS data
        FROM game.battles b JOIN game.players p ON p.id=b.data->'participants'->>0
        WHERE b.channel=%s AND b.data->>'format'=%s AND (b.data->>'status'='ACTIVE' OR b.id=%s)
        ORDER BY b.id""",
        (watching, player["channel"], FORMAT, watching),
    ).fetchall()
    for row in rows:
        b = row["data"]
        if b["id"] != row["id"] or b["channel"] != player["channel"]:
            continue
        if b["status"] == game_states.BATTLE_FINISHED and watching == b["id"]:
            me["spectatorResult"] = public_result(
                dict(
                    id=b["id"],
                    result=b["result"],
                    finalActions=b.get("spectatorActions", []),
                )
            )
            continue
        if b["status"] != game_states.BATTLE_ACTIVE or not matches(world, b):
            continue
        name = row["name"] or "여행자"
        if data.get("mode") == game_states.PLAYER_FIELD and player["id"] not in b["participants"]:
            if b.get("storySceneId"):
                result["storyBattles"].append(dict(battleId=b["id"], monsterId=b["monsterId"], name=name))
            else:
                for monster in visible:
                    if monster["id"] == b["monsterId"]:
                        monster["spectatableBattleId"] = b["id"]
            if watching == b["id"]:
                result["spectating"] = public_view(b, name, data)
        if (own == b["id"] and player["id"] in b["participants"]) or (
            watching == b["id"] and result["spectating"]
        ):
            result["spectatorChatRevision"] = row["revision"]
    return result
