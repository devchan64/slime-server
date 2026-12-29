"""장면별 몬스터 원장은 새 전투에만 적용한다. 인물 결투와 저장된 전투는 별도로 유지한다."""
import json
from collections import Counter
from pathlib import Path

from app import rule_codes
from app.rule_errors import RuleError, require

ROOT = Path(__file__).resolve().parents[1] / ".local" / "story-fields" / "story-opponents"
FILE = "{}-opponents-main.json"
LEDGER, SCENES, NAMES = "opponentLedger", "scenes", "names"
SCENE_ID, SPECIES, BATTLE_STATS = "sceneId", "species", "battleStats"
OPTIONS, LABEL = "options", "label"
MONSTERS, OPPONENTS = "storyMonsters", "opponents"
ACTOR, STATS, DEFAULT_ACTOR = "battleActor", "monsterStats", "slime"
ERROR = "장면의 적 편성 원장을 확인하세요."


def read_lineup(pack, name, step):
    """원장 사용을 선언한 작품에서 누락된 장면을 임의의 단일 몬스터로 대체하지 않는다."""
    try:
        source = json.loads((ROOT / FILE.format(name)).read_bytes())
        ids = source[SCENES][step[SCENE_ID]]
        names = source[NAMES]
        if not isinstance(ids, list) or not ids or not isinstance(names, dict):
            raise ValueError(ERROR)
        for species in ids:
            if not isinstance(species, str) or not pack[BATTLE_STATS].get(species):
                raise ValueError(ERROR)
            if not isinstance(names[species], str) or not names[species].strip():
                raise ValueError(ERROR)
        return ids, names
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise RuleError(rule_codes.STORY_UNAVAILABLE, ERROR) from error


def label(pack, name, step):
    if pack.get(LEDGER):
        ids, names = read_lineup(pack, name, step)
        groups = [names[key] if count == 1 else f"{names[key]} ×{count}" for key, count in Counter(ids).items()]
        step[OPTIONS][0][LABEL] = " · ".join(groups) + " 전투 시작"


def encounter(pack, name, step, field):
    """클라이언트 입력 없이 서버의 장면과 필드에 등록된 종으로만 편성한다."""
    ids = read_lineup(pack, name, step)[0] if pack.get(LEDGER) else [step[SPECIES]]
    stats = pack[BATTLE_STATS]
    require(all(key in field[SPECIES] and stats.get(key) for key in ids), rule_codes.STORY_UNAVAILABLE, ERROR)
    if len(ids) == 1:
        return dict(battleActor=ids[0], monsterStats=stats[ids[0]])
    return {MONSTERS: [dict(battleActor=key, combatStats=stats[key].copy()) for key in ids]}


def battle_enemies(encounter):
    """인물 상대 명단은 고유 외형을 사용하고 몬스터는 종별 장비와 스킬을 적용한다."""
    return encounter.get(OPPONENTS) or encounter.get(MONSTERS) or [
        dict(combatStats=encounter[STATS], battleActor=encounter.get(ACTOR, DEFAULT_ACTOR))
    ]
