"""서버 검증 이벤트로 업적 체크리스트·포인트 원장·스킬 획득을 함께 갱신한다."""
from app.domain import achievement_codes
from app.domain.equipment_slots import REQUIRED_TOOL
from app.item_catalog import TRACE_STARTER
from app.domain.swordplay import GROWTH, CAP
from app.achievement_catalog import (
    PATH as PATH,
    Identifier as Identifier,
    Positive as Positive,
    AchievementCatalogIdentifier as AchievementCatalogIdentifier,
    HUNT_SP_BY_TARGET as HUNT_SP_BY_TARGET,
    skills as skills,
    monster_definition as monster_definition,
    read_catalog as read_catalog,
    StrictModel as StrictModel,
    Criterion as Criterion,
    Achievement as Achievement,
    Catalog as Catalog,
    load_catalog as load_catalog,
    CATALOG as CATALOG,
)
from app.domain import game_states
from app.domain.battle_skills import (
    ACTIONS, CONFIRMED_SKILL, DAMAGE_EFFECTS, DEFENSE_RATE, EFFECT, NAME, REQUIRED_LEVEL,
    REQUIRES_FEEDING_ANATOMY, SKILL_ID, STATUS, defense_rate,
)
from app.domain.battle_stats import DRAIN, POWER, REQUIRED_EQUIPMENT
from app.domain.action_points import AP_COST
from slime_engine.targeting import MAXIMUM_RANGE, MINIMUM_RANGE
from functools import lru_cache
import re
from app.postgres_game_inventory import catalog
from app.monster_profiles import profiles
from app.postgres_game_economy import cards
from pathlib import Path
from app.postgres_game_progression import grant_cp, validate_cp



SKILLBOOK_CATEGORY = "skillbook"
ENGLISH_TRANSLATION = "english"
STORY_PROLOGUE = "storyPrologue"

TARGETED_EVENTS = (achievement_codes.SPECIES_HUNT, achievement_codes.SKILL_USE)
RECORDABLE_EVENTS = frozenset({achievement_codes.BATTLE_WIN, achievement_codes.EVENT_COMPLETED, *TARGETED_EVENTS})


def resolve_player_achievement_catalog(current_player_data=None):
    current_player_record=current_player_data or {}
    current_legacy_progress=current_player_record.get('achievements',{})
    current_visible_definitions={current_achievement_identifier:current_achievement_definition
        for current_achievement_identifier,current_achievement_definition in CATALOG.achievements.items()
        if not current_achievement_identifier.startswith('general-hunt-') or current_achievement_identifier in current_legacy_progress}
    season_id = current_player_record.get("achievementSeasonId", achievement_codes.INITIAL_SEASON)
    current_visible_definitions.update(build_season_hunt_catalog(season_id).achievements)
    current_visible_definitions.update(build_skill_use_catalog(season_id).achievements)
    from app.postgres_game_daily import SEASON_LOGIN_ACHIEVEMENT_ID, season_login_active
    if not season_login_active(current_player_record):
        current_visible_definitions.pop(SEASON_LOGIN_ACHIEVEMENT_ID, None)
    return current_visible_definitions


def definitions(current_player_data=None):
    """이전 한국어 필드는 유지하고 표시용 번역만 추가한다."""
    entries = completed_book_records(current_player_data or {})
    for key, definition in resolve_player_achievement_catalog(current_player_data).items():
        value = definition.model_dump(exclude={'englishName', 'checklist', 'completionRecordOnly'})
        value['translations'] = dict(ko=dict(name=definition.name), en=dict(name=definition.englishName))
        value['checklist'] = {
            cid: criterion.model_dump(exclude={'englishDescription'}, exclude_none=True) | dict(translations=dict(
                ko=dict(description=criterion.description), en=dict(description=criterion.englishDescription)))
            for cid, criterion in definition.checklist.items()
        }
        entries[key] = value
    return dict(version=CATALOG.version, achievements=entries)


def initial_achievements(season_id=achievement_codes.INITIAL_SEASON):
    return dict(achievements={}, cpLedger=[], achievementSeasonId=season_id,
                seasonalAchievements={}, seasonTransitions=[], victoryRewardMigration=1, speciesHuntMigration=3)


def migrate_season_state(data):
    """분류 도입 전 업적은 일반업적으로 보존한다. 기존 지급량은 변경하지 않는다."""
    fields = {"achievementSeasonId", "seasonalAchievements", "seasonTransitions"}
    present = fields.intersection(data)
    if present == fields:
        return False
    if present:
        raise ValueError("시즌 업적 저장 필드가 일부만 존재합니다.")
    data.update(achievementSeasonId=achievement_codes.INITIAL_SEASON, seasonalAchievements={}, seasonTransitions=[])
    for entry in data["cpLedger"]:
        entry["scope"] = achievement_codes.GENERAL
        entry["seasonId"] = None
    return True


def progress_store(data, scope):
    if scope == achievement_codes.GENERAL:
        return data["achievements"]
    return data["seasonalAchievements"].setdefault(data["achievementSeasonId"], {})


def achievement_points(data):
    general = sum(e["amount"] for e in data["cpLedger"] if e["scope"] == achievement_codes.GENERAL)
    seasonal = sum(e["amount"] for e in data["cpLedger"] if e["scope"] == achievement_codes.SEASONAL)
    current_legacy_adjustments = 0
    for current_transition_record in data['seasonTransitions']:
        if current_transition_record.get('resetPolicy') == achievement_codes.NEW_LIFE:
            current_legacy_adjustments = 0
        else:
            current_legacy_adjustments += current_transition_record['adjustment']
    seasonal += current_legacy_adjustments
    return dict(general=general, seasonal=seasonal, total=general + seasonal)


def record_event(data, event, source_id, now, *, current_target_identifier=None, current_achievement_catalog=None, current_event_quantity=1):
    """호출자는 검증된 이벤트를 중복 배제하고 플레이어 잠금 내에서 저장한다."""
    if event not in RECORDABLE_EVENTS or not isinstance(source_id, str) or not source_id:
        raise ValueError("지원하지 않는 업적 이벤트 또는 누락된 출처 ID입니다.")
    if event == achievement_codes.SPECIES_HUNT:
        monster_definition(current_target_identifier)
    elif event == achievement_codes.SKILL_USE:
        if current_target_identifier not in skills():
            raise ValueError('등록되지 않은 스킬의 사용 업적입니다.')
    elif current_target_identifier is not None:
        raise ValueError('사냥·스킬 사용에만 별도 대상을 지정합니다.')
    has_target = event in TARGETED_EVENTS
    if (
        type(current_event_quantity) is not int
        or current_event_quantity < 1
        or (not has_target and current_event_quantity != 1)
    ):
        raise ValueError('사냥·스킬 사용 수량은 양의 정수이며 다른 이벤트의 수량은 1이어야 합니다.')
    current_matching_identifier = current_target_identifier if has_target else source_id
    current_event_catalog = CATALOG if current_achievement_catalog is None else current_achievement_catalog
    if event == achievement_codes.SPECIES_HUNT:
        current_event_catalog = build_season_hunt_catalog(data['achievementSeasonId'])
    if event == achievement_codes.SKILL_USE:
        current_event_catalog = build_skill_use_catalog(data['achievementSeasonId'])
    if event == achievement_codes.BATTLE_WIN:
        # 폐기된 이벤트는 과거 호출이 남아 있어도 진행·보상을 추가하지 않는다.
        return
    validate_cp(data)
    for achievement_id, definition in current_event_catalog.achievements.items():
        if not any(current_criterion_definition.event == event and
                (current_criterion_definition.eventId is None or current_criterion_definition.eventId == current_matching_identifier)
                for current_criterion_definition in definition.checklist.values()):
            continue
        wrong_scope = (achievement_id in data["achievements"] if definition.scope == achievement_codes.SEASONAL
                       else any(achievement_id in items for items in data["seasonalAchievements"].values()))
        if wrong_scope:
            raise ValueError(f"기존 업적의 분류 변경에는 명시적 마이그레이션이 필요합니다: {achievement_id}")
        progress = progress_store(data, definition.scope).setdefault(achievement_id, dict(
            revision=definition.revision, checklist={}, completedAt=None))
        if progress["completedAt"] is not None:
            continue
        if progress["revision"] != definition.revision:
            raise ValueError(f"업적 조건 변경에는 명시적인 진행 상태 마이그레이션이 필요합니다: {achievement_id}")
        for criterion_id, criterion in definition.checklist.items():
            item = progress["checklist"].setdefault(criterion_id, dict(count=0, completedAt=None))
            if (criterion.event == event and (criterion.eventId is None or criterion.eventId == current_matching_identifier)
                    and item["count"] < criterion.target):
                item["count"] = min(criterion.target,item["count"] + current_event_quantity)
                if item["count"] == criterion.target:
                    item["completedAt"] = now
        if all(progress["checklist"][key]["completedAt"] is not None for key in definition.checklist):
            season_id = data["achievementSeasonId"] if definition.scope == achievement_codes.SEASONAL else None
            entry_id = (f"achievement:{achievement_id}" if season_id is None
                        else f"season:{season_id}:achievement:{achievement_id}")
            if any(entry["id"] == entry_id for entry in data["cpLedger"]):
                raise ValueError(f"업적 체크리스트와 CP 원장이 일치하지 않습니다: {achievement_id}")
            if definition.cp:
                grant_cp(data, definition.cp, definition.scope)
            if definition.sp:
                if type(data['sp']) is not int or data['sp'] < 0:
                    raise ValueError('SP 잔고가 올바르지 않습니다.')
                if any(entry['id'] == entry_id for entry in data['spLedger']):
                    raise ValueError('업적 체크리스트와 SP 원장이 일치하지 않습니다.')
                data['sp'] += definition.sp
                data['spLedger'].append(dict(id=entry_id, achievementId=achievement_id,
                    revision=definition.revision, scope=definition.scope, seasonId=season_id,
                    amount=definition.sp, balanceAfter=data['sp'], sourceType=event,
                    sourceId=source_id, createdAt=now))
            acquired = []
            for skill_id in definition.skills:
                if skill_id not in data["skills"]:
                    data["skills"][skill_id] = 0
                    data.setdefault("skillGrowthBaselines", {})[skill_id] = 0
                    acquired.append(skill_id)
            progress["skillRewards"] = list(definition.skills)
            progress["acquiredSkills"] = acquired
            progress["completedAt"] = now
            progress.update(rewardId=entry_id, sourceType=event, sourceId=source_id)
            if definition.cp:
                data["cpLedger"].append(dict(id=entry_id, achievementId=achievement_id,
                revision=definition.revision, scope=definition.scope, seasonId=season_id,
                amount=definition.cp, balanceAfter=data["cp"],
                generalBalanceAfter=data["cpGeneral"], seasonalBalanceAfter=data["cpSeasonal"],
                sourceType=event, sourceId=source_id, createdAt=now))
            # 버전은 상위 명령이 한 번만 증가시킨다.


def checklist_view(data, current_server_time=None):
    """신규 업적과 아직 시작하지 않은 업적도 읽기 전용 체크리스트로 제공한다."""
    from copy import deepcopy
    result = deepcopy(data["achievements"])
    result.update(deepcopy(data["seasonalAchievements"].get(data["achievementSeasonId"], {})))
    visible = resolve_player_achievement_catalog(data)
    for achievement_id, definition in visible.items():
        result.setdefault(achievement_id, dict(revision=definition.revision,
            completedAt=None, checklist={key: dict(count=0, completedAt=None)
                for key in definition.checklist}))
    from app.postgres_game_daily import SEASON_LOGIN_ACHIEVEMENT_ID, daily_login_progress
    if SEASON_LOGIN_ACHIEVEMENT_ID in visible:
        result[SEASON_LOGIN_ACHIEVEMENT_ID] = daily_login_progress(data, current_server_time)
    else:
        result.pop(SEASON_LOGIN_ACHIEVEMENT_ID, None)
    return result

SPECIES_HUNT_CATALOG_PATH = Path(__file__).resolve().parents[1]/'ledger/achievements/species-hunts.yaml'
SPECIES_HUNT_ACHIEVEMENTS = load_catalog(SPECIES_HUNT_CATALOG_PATH)
SPECIES_HUNT_BATTLE_RESULTS = frozenset({game_states.BATTLE_WIN,game_states.BATTLE_LOSS,game_states.BATTLE_SURRENDER,'TIMEOUT','PREPARATION_FAILED'})
SPECIES_HUNT_THRESHOLD_VALUES = tuple(HUNT_SP_BY_TARGET)


@lru_cache(maxsize=8)
def build_season_hunt_catalog(current_season_identifier):
    """기존 번역은 보존하고 신규 종과 추가 단계는 등록된 종 이름으로 생성한다."""
    if not isinstance(current_season_identifier,str) or not re.fullmatch(r'[a-z][a-z0-9_]*',current_season_identifier):
        raise ValueError('사냥 업적의 시즌 ID가 올바르지 않습니다.')
    definitions = {}
    for species, monster in profiles()[2].items():
        for target, sp in HUNT_SP_BY_TARGET.items():
            legacy_id = f'general-hunt-{species}' + (f'-{target}' if target != 1 else '')
            legacy = SPECIES_HUNT_ACHIEVEMENTS.achievements.get(legacy_id)
            if legacy:
                criterion = next(iter(legacy.checklist.values()))
                if (criterion.event, criterion.eventId, criterion.target) != (achievement_codes.SPECIES_HUNT, species, target):
                    raise ValueError('종별 처치 업적 ID·대상 종·목표가 일치하지 않습니다.')
                definition = legacy.model_dump() | dict(scope=achievement_codes.SEASONAL)
            else:
                key = 'hunt_once' if target == 1 else 'hunt_total'
                definition = dict(scope=achievement_codes.SEASONAL, revision=1, cp=1, sp=sp,
                    name=f'{monster["name"]} {target:,}마리 사냥', englishName=f'{monster["englishName"]}: {target:,} Hunts',
                    checklist={key: dict(event=achievement_codes.SPECIES_HUNT, eventId=species, target=target,
                        description=f'{monster["name"]} {target:,}마리 실제 처치',
                        englishDescription=f'Defeat {target:,} {monster["englishName"]} monsters.')})
            definitions[f'season-hunt-{current_season_identifier}-{species}-{target}'] = definition
    return Catalog.model_validate(dict(version=1, achievements=definitions))


def has_completed_species_hunt(current_player_data,current_species_identifier):
    # 기존 일반 완료 자격은 보존하며 새 플레이어는 현 시즌 1마리 달성으로 이용한다.
    current_legacy_progress=current_player_data['achievements'].get('general-hunt-'+current_species_identifier,{})
    if current_legacy_progress.get('completedAt') is not None:
        return True
    current_season_identifier=current_player_data['achievementSeasonId']
    current_season_progress=current_player_data['seasonalAchievements'].get(current_season_identifier,{})
    return current_season_progress.get(f'season-hunt-{current_season_identifier}-{current_species_identifier}-1',{}).get('completedAt') is not None


SKILL_USE_TARGET_COUNTS = (1, 10, 100)
SKILL_USE_POINT_REWARD = 1


@lru_cache(maxsize=8)
def build_skill_use_catalog(current_season_identifier):
    if not isinstance(current_season_identifier, str) or not re.fullmatch(r'[a-z][a-z0-9_]*', current_season_identifier):
        raise ValueError('스킬 사용 업적의 시즌 ID가 올바르지 않습니다.')
    current_achievement_definitions = {}
    for current_skill_identifier, current_skill_definition in skills().items():
        for current_target_count in SKILL_USE_TARGET_COUNTS:
            current_achievement_identifier = f'season-skill-use-{current_season_identifier}-{current_skill_identifier}-{current_target_count}'
            current_achievement_definitions[current_achievement_identifier] = dict(
                scope=achievement_codes.SEASONAL, repeat=achievement_codes.ONCE, revision=1, cp=SKILL_USE_POINT_REWARD, sp=SKILL_USE_POINT_REWARD,
                name=f'{current_skill_definition["name"]} 액션 {current_target_count}회 사용',
                englishName=f'Use {current_skill_definition["english"]["name"]} actions {current_target_count} times',
                checklist=dict(use_total=dict(event=achievement_codes.SKILL_USE, eventId=current_skill_identifier, target=current_target_count,
                    description=f'{current_skill_definition["name"]} 액션을 {current_target_count}회 사용한다.',
                    englishDescription=f'Use {current_skill_definition["english"]["name"]} actions {current_target_count} times.')))
    return Catalog.model_validate(dict(version=1, achievements=current_achievement_definitions))


RETIRED_BOOK_CARD_IDS = {
    name + '-book': name + '-card' for name in (
        'first-aid', 'scouting', 'monster-lore', 'longsword', 'hunting', 'fire-magic',
        'ice-magic', 'healing-magic', 'mineral-exploration', 'treasure-exploration',
    )
}


def project_retired_attachments(attachments):
    result = []
    for entry in attachments:
        if entry.get('category') == SKILLBOOK_CATEGORY:
            entry = dict(entry, category='skill_card', itemId=RETIRED_BOOK_CARD_IDS[entry['itemId']])
        result.append(entry)
    return result


def completed_book_records(data):
    """달성한 내역은 표시하되 진행·보상 계산에는 참여시키지 않는다."""
    result = {}
    for book_id, card_id in RETIRED_BOOK_CARD_IDS.items():
        identifier = 'possess-' + book_id
        progress = data.get('achievements', {}).get(identifier)
        if not progress or progress.get('completedAt') is None:
            continue
        skill = skills()[cards()[card_id]["grantsSkill"]]
        name = skill["name"] + ' 입문서 소지 (과거 기록)'
        english_name = 'Owned ' + skill["english"]["name"] + ' Primer (retired)'
        result[identifier] = dict(name=name, revision=progress['revision'], scope=achievement_codes.GENERAL, repeat=achievement_codes.ONCE,
            cp=0, sp=0, skills=list(progress.get('skillRewards', [])), translations=dict(ko=dict(name=name), en=dict(name=english_name)),
            checklist={key: dict(description=name, target=1, event='book_possessed', eventId=book_id,
                translations=dict(ko=dict(description=name), en=dict(description=english_name)))
                for key in progress['checklist']})
    return result


def prepare(data):
    data.setdefault("cp", 0)
    data.setdefault("cpSeasonal", 0)
    data.setdefault("cpGeneral", data["cp"] - data["cpSeasonal"])
    data.setdefault("sp", 0)
    data.setdefault("spLedger", [])
    data.setdefault("skills", {})
    for key, value in initial_achievements().items():
        data.setdefault(key, value)


def settle_battle(data, pid, battle, now):
    from collections import Counter

    prepare(data)
    defeated = Counter(unit["appearance"] for unit in battle["units"]
                       if unit["side"] == game_states.ENEMY_SIDE and not unit.get("storyOpponent") and not unit["hp"])
    for key, count in defeated.items():
        if key in profiles()[2]:
            record_event(data, achievement_codes.SPECIES_HUNT, battle["id"], now,
                         current_target_identifier=key, current_event_quantity=count)
    for key, count in battle.get("skillUses", {}).get(pid, {}).items():
        record_event(data, achievement_codes.SKILL_USE, battle["id"], now,
                     current_target_identifier=key, current_event_quantity=count)


SKILL_ACTION_FIELDS = (
    NAME, REQUIRED_LEVEL, AP_COST, POWER, REQUIRED_EQUIPMENT,
    EFFECT, MINIMUM_RANGE, MAXIMUM_RANGE, DRAIN, REQUIRES_FEEDING_ANATOMY,
)


def skill_definitions() -> dict:
    """장착 전 안내는 현재 카탈로그를 사용한다. 진행 중인 전투는 저장한 동작 정의를 따로 읽는다."""
    result = {}
    for key, spec in skills().items():
        values = {k: v for k, v in spec.items() if k != ENGLISH_TRANSLATION}
        ko = dict(name=spec["name"], description=spec["description"])
        actions = []
        for action_id, action in catalog()[ACTIONS].items():
            if action[SKILL_ID] != key or action.get(STATUS) != CONFIRMED_SKILL:
                continue
            entry = dict(actionId=action_id, **{field: action.get(field) for field in SKILL_ACTION_FIELDS})
            if REQUIRED_TOOL in action:
                tool_id = action[REQUIRED_TOOL]
                tool = catalog()["craft"].get(tool_id) or catalog()[TRACE_STARTER][tool_id]
                entry.update(requiredToolId=tool_id, requiredToolNames=dict(ko=tool["name"], en=tool["englishName"]))
            for field in (GROWTH, CAP):
                if field in action:
                    entry[field] = action[field]
            if action[EFFECT] in DAMAGE_EFFECTS:
                entry[DEFENSE_RATE] = defense_rate(action)
            actions.append(entry)
        result[key] = dict(values, id=key, translations=dict(ko=ko, en=spec["english"]), actions=actions)
    return result


def player_view(player):
    from app.costume_policy import policy

    data = player["data"]
    prepare(data)
    season = data["achievementSeasonId"]
    progress = display = None
    from app import trace_story
    spec = policy()[0]["seasons"].get(season)
    if trace_story.owns_story(data) and trace_story.REVIEW not in data:
        progress = trace_story.achievement_progress(data)
        display = dict(number=trace_story.STORY_NUMBER, names=dict(ko="트레이스", en="Trace"))
    elif spec and not data.get("openWorldOnly") and "developerStoryCheckpoint" not in data:
        total = spec["sceneCount"]
        playback = data.get("garamPlayback", {})
        completed = set(playback.get("completedScenes", []))
        previous = data.get(STORY_PROLOGUE) or {}
        if (previous.get("completionScope") == dict(playerId=player["id"], seasonId=season)
                and previous.get("storyId") == spec["storyId"] and not previous.get("developerStoryReview")
                and "developerRehearsalSource" not in previous):
            completed.update(previous.get("completedScenes", []))
        scenes = [f"{spec['storyId']}-SC{i:04}" for i in range(1,total+1)]
        count = len(completed.intersection(scenes))
        progress = dict(number=spec["number"], storyId=spec["storyId"], completed=count, total=total,
                        percent=count*100//total, endingReached=scenes[-1] in completed)
        display = dict(number=spec["number"], names=dict(ko="캐릭터 스토리", en="Character Stories"))
    return dict(achievements=checklist_view(data), sp=data["sp"], spLedger=data["spLedger"],
                cpLedger=data["cpLedger"], cp=data["cp"], cpGeneral=data["cpGeneral"],
                cpSeasonal=data["cpSeasonal"], seasonId=season, seasonDisplay=display, storyProgress=progress,
                points=achievement_points(data), seasonTransitions=data["seasonTransitions"],
                history={s: {k: v for k,v in record.items() if k != STORY_PROLOGUE}
                         for s,record in data.get("achievementHistory", {}).items()})
