"""캐릭터별 일일 로그인 보상. 호출자는 플레이어 잠금·트랜잭션을 소유한다."""
from app.domain import achievement_codes
from app.domain import game_states
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo
import math
import time
from app.achievement_catalog import CATALOG
from app.postgres_game_progression import grant_cp, validate_cp

SEASON_LOGIN_ACHIEVEMENT_ID = 'seasonal_daily_login'
SEASON_LOGIN_TIME_ZONE = ZoneInfo('Asia/Seoul')


def season_login_date(current_server_time):
    if type(current_server_time) not in (int,float) or not math.isfinite(current_server_time) or current_server_time < 0:
        raise ValueError('로그인 보상 서버 시각이 올바르지 않습니다.')
    return datetime.fromtimestamp(current_server_time,SEASON_LOGIN_TIME_ZONE).date().isoformat()


def season_login_active(current_player_data):
    from app.costume_policy import policy
    return bool(current_player_data.get('name') and current_player_data.get('achievementSeasonId')
                and current_player_data.get("playMode") == game_states.WORLD_STORY and policy()[0]["serviceStatus"] == game_states.SERIES_OPEN)


def daily_login_receipt(current_player_data, current_reward_date):
    current_reward_identifier = f'achievement:{SEASON_LOGIN_ACHIEVEMENT_ID}:date:{current_reward_date}'
    current_currency_entries = [[current_ledger_entry for current_ledger_entry in current_player_data[current_ledger_name] if current_ledger_entry['id'] == current_reward_identifier] for current_ledger_name in ('cpLedger','spLedger')]
    if [len(current_entries) for current_entries in current_currency_entries] not in ([0,0],[1,1]):
        raise ValueError('일일 로그인 CP·SP 원장이 누락되거나 중복되었습니다.')
    if not current_currency_entries[0]:
        return None
    current_cp_entry, current_sp_entry = current_currency_entries[0][0], current_currency_entries[1][0]
    for current_ledger_entry in (current_cp_entry,current_sp_entry):
        if (
            current_ledger_entry['achievementId'] != SEASON_LOGIN_ACHIEVEMENT_ID
            or current_ledger_entry['scope'] != achievement_codes.SEASONAL
            or current_ledger_entry['amount'] != 1
            or current_ledger_entry['sourceId'] != current_reward_date
        ):
            raise ValueError('일일 로그인 원장의 지급 근거가 올바르지 않습니다.')
    if current_cp_entry['seasonId'] != current_sp_entry['seasonId'] or current_cp_entry['createdAt'] != current_sp_entry['createdAt']:
        raise ValueError('일일 로그인 CP·SP 원장의 시즌·시각이 일치하지 않습니다.')
    return current_cp_entry


def grant_season_login(current_player_data, current_server_time):
    current_reward_date = season_login_date(current_server_time)
    if not season_login_active(current_player_data):
        return False
    validate_cp(current_player_data)
    if type(current_player_data['sp']) is not int or current_player_data['sp'] < 0:
        raise ValueError('SP 잔고가 올바르지 않습니다.')
    if daily_login_receipt(current_player_data,current_reward_date) is not None:
        return False
    current_reward_definition = CATALOG.achievements[SEASON_LOGIN_ACHIEVEMENT_ID]
    if (
        current_reward_definition.cp != 1
        or current_reward_definition.sp != 1
        or current_reward_definition.repeat != achievement_codes.DAILY
    ):
        raise ValueError('오픈월드 일일 로그인 보상은 CP 1·SP 1이어야 합니다.')
    updated_player_data = deepcopy(current_player_data)
    grant_cp(updated_player_data,1,achievement_codes.SEASONAL)
    updated_player_data['sp'] += 1
    common_reward_fields = dict(id=f'achievement:{SEASON_LOGIN_ACHIEVEMENT_ID}:date:{current_reward_date}',achievementId=SEASON_LOGIN_ACHIEVEMENT_ID,
        revision=current_reward_definition.revision,scope=achievement_codes.SEASONAL,seasonId=current_player_data['achievementSeasonId'],amount=1,
        sourceType=achievement_codes.DAILY_LOGIN,sourceId=current_reward_date,createdAt=current_server_time)
    updated_player_data['cpLedger'].append(common_reward_fields | dict(balanceAfter=updated_player_data['cp'],generalBalanceAfter=updated_player_data['cpGeneral'],seasonalBalanceAfter=updated_player_data['cpSeasonal']))
    updated_player_data['spLedger'].append(common_reward_fields | dict(balanceAfter=updated_player_data['sp']))
    current_player_data.update(updated_player_data)
    return True


def daily_login_progress(current_player_data, current_server_time=None):
    current_server_time = time.time() if current_server_time is None else current_server_time
    current_reward_date = season_login_date(current_server_time)
    current_reward_receipt = daily_login_receipt(current_player_data,current_reward_date)
    current_completed_time = current_reward_receipt['createdAt'] if current_reward_receipt and current_reward_receipt['seasonId'] == current_player_data['achievementSeasonId'] else None
    return dict(revision=CATALOG.achievements[SEASON_LOGIN_ACHIEVEMENT_ID].revision,date=current_reward_date,
        completedAt=current_completed_time,available=season_login_active(current_player_data),
        checklist=dict(login_today=dict(count=int(current_completed_time is not None),completedAt=current_completed_time)))
