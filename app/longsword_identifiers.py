"""이전 저장 상태 및 명령에서만 옛 식별자를 허용한다. 이름·대화·요청 ID는 보존한다."""
from app.domain import achievement_codes
import re

LEGACY_BOOK_ACHIEVEMENT = "possess-two-hand-sword-book"
ACHIEVEMENT_ID = "achievementId"
BATTLE_ACTION_LOADOUT = "battleActionLoadout"
BATTLE_SKILL_LOADOUT = "battleSkillLoadout"
IDENTIFIER = "id"
EVENT_ID = "eventId"
SEASONAL_ACHIEVEMENTS = "seasonalAchievements"
BOOK_POSSESSED = "book_possessed"

LEGACY_SKILL_IDENTIFIERS = {'two_handed_swordsmanship': 'longsword_technique'}
LEGACY_ACTION_IDENTIFIERS = {
    'two_hand_cut': 'longsword_cut',
    'two_hand_sweep': 'longsword_sweep',
    'two_hand_crushing_cut': 'longsword_crushing_cut',
}
LEGACY_WEAPON_CATEGORIES = {'two_handed_sword': 'longsword'}
LEGACY_BOOK_IDENTIFIERS = {'two-hand-sword-book': 'longsword-book'}
LEGACY_CARD_IDENTIFIERS = {'two-hand-sword-card': 'longsword-card'}
LEGACY_ACHIEVEMENT_PATTERN = re.compile(r'(season-skill-use-[a-z][a-z0-9_]*-)two_handed_swordsmanship-([0-9]+)')


def canonical_achievement_identifier(current_identifier):
    if current_identifier == LEGACY_BOOK_ACHIEVEMENT:
        return 'possess-longsword-book'
    match = LEGACY_ACHIEVEMENT_PATTERN.fullmatch(current_identifier)
    if match:
        return f'{match[1]}longsword_technique-{match[2]}'
    return current_identifier


# 데이터의 의미를 아는 필드에만 적용한다. 동일한 문자열인 다른 종류의 ID는 허용하지 않는다.
IDENTIFIER_MAP_FIELDS = {
    **dict.fromkeys(('skills', 'learnedSkills', 'skillGrowthBaselines', 'skillUseLocks', 'skillDefinitions'), LEGACY_SKILL_IDENTIFIERS),
    'battleSkillActions': LEGACY_ACTION_IDENTIFIERS,
    'skillCards': LEGACY_CARD_IDENTIFIERS,
    'skillbooks': LEGACY_BOOK_IDENTIFIERS,
    'legacySkillbookReceipts': LEGACY_BOOK_IDENTIFIERS,
}
IDENTIFIER_VALUE_FIELDS = {
    **dict.fromkeys(('skill', 'skillId', 'grantsSkill', 'skills', 'skillRewards', 'acquiredSkills', BATTLE_SKILL_LOADOUT), LEGACY_SKILL_IDENTIFIERS),
    'actionId': LEGACY_ACTION_IDENTIFIERS,
    'category': LEGACY_WEAPON_CATEGORIES,
    'requiredEquipment': LEGACY_WEAPON_CATEGORIES,
    'cardId': LEGACY_CARD_IDENTIFIERS,
    'definitionId': LEGACY_BOOK_IDENTIFIERS,
    'bookId': LEGACY_BOOK_IDENTIFIERS,
    'legacyBookId': LEGACY_BOOK_IDENTIFIERS,
    'itemId': LEGACY_BOOK_IDENTIFIERS | LEGACY_CARD_IDENTIFIERS,
}


def project_longsword_identifiers(current_value, current_field='', *, previous_ids=False):
    """DB 이관 및 과거 응답 투영. 역방향은 옛 명령의 재시도 비교 전용이다."""
    if isinstance(current_value, str):
        if current_field == ACHIEVEMENT_ID:
            return canonical_achievement_identifier(current_value)
        current_aliases = IDENTIFIER_VALUE_FIELDS.get(current_field, {})
        if previous_ids:
            current_aliases = {new: old for old, new in current_aliases.items()}
        return current_aliases.get(current_value, current_value)
    if isinstance(current_value, list):
        projected_items = [project_longsword_identifiers(item, current_field, previous_ids=previous_ids)
                           for item in current_value]
        if current_field == BATTLE_SKILL_LOADOUT and len(set(projected_items)) != len(set(current_value)):
            raise ValueError('롱소드 검술의 이전·현재 전투 슬롯이 중복되었습니다.')
        return projected_items
    if not isinstance(current_value, dict):
        return current_value
    projected_record = {}
    current_aliases = IDENTIFIER_MAP_FIELDS.get(current_field, {})
    for key, value in current_value.items():
        projected_key = current_aliases.get(key, key)
        if current_field in ('achievements', 'achievementDefinitions', 'achievementProgress'):
            projected_key = canonical_achievement_identifier(key)
        if projected_key in projected_record:
            raise ValueError(f'롱소드 식별자 이관 충돌: {projected_key}')
        if key == IDENTIFIER and current_field in ('cpLedger', 'spLedger') and isinstance(value, str):
            prefix, separator, identifier = value.rpartition('achievement:')
            if separator:
                value = prefix + separator + canonical_achievement_identifier(identifier)
        elif key == IDENTIFIER and current_field in ('longsword_technique', 'weaponSkill'):
            value = LEGACY_SKILL_IDENTIFIERS.get(value, value)
        elif key == EVENT_ID and current_value.get('event') in (achievement_codes.SKILL_USE, BOOK_POSSESSED):
            aliases = LEGACY_SKILL_IDENTIFIERS if current_value['event'] == achievement_codes.SKILL_USE else LEGACY_BOOK_IDENTIFIERS
            value = aliases.get(value, value)
        elif key not in ('replay', 'legacyLongswordReplay', 'achievementHistory'):
            nested_field = 'achievements' if current_field == SEASONAL_ACHIEVEMENTS else projected_key
            value = project_longsword_identifiers(value, nested_field, previous_ids=previous_ids)
        projected_record[projected_key] = value
    return projected_record
