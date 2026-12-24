"""정찰 전 필드 심볼의 공개 필드만 복사한다. 내부 배치·전투 기록은 제외한다."""
from copy import deepcopy


PUBLIC_FIELD_MONSTER_KEYS = frozenset({
    'id', 'position', 'facing', 'disposition', 'state', 'appearance', 'sizeClass',
    'name', 'nameTranslations', 'monsterTypeId', 'heightRatio',
})
PUBLIC_MONSTER_MOVEMENT_KEYS = frozenset({'mode', 'interval'})


def project_field_monster(current_monster_record):
    public_monster_record = {
        current_field_name: deepcopy(current_field_value)
        for current_field_name, current_field_value in current_monster_record.items()
        if current_field_name in PUBLIC_FIELD_MONSTER_KEYS
    }
    if 'movement' in current_monster_record:
        public_monster_record['movement'] = {
            current_field_name: deepcopy(current_field_value)
            for current_field_name, current_field_value in current_monster_record['movement'].items()
            if current_field_name in PUBLIC_MONSTER_MOVEMENT_KEYS
        }
    if current_monster_record['state'] == 'ENGAGED':
        if current_monster_record.get('spectatableBattleId'):
            public_monster_record['spectatableBattleId'] = current_monster_record['spectatableBattleId']
        public_monster_record['combatIndicator'] = dict(effect='BATTLE_ACTIVE',
            labelTranslations=dict(ko='전투 중', en='In battle'))
    return public_monster_record
