"""게임 API 배포 시 추가 HTTP 보호 정책을 선택한다."""
import os


APP_ENVIRONMENT_KEY = "APP_ENV"
LOCAL_STAGE = "local"
SERVICE_STAGE = "service"
PRODUCTION_STAGE = "prod"
PROTECTION_ON = "on"
PROTECTION_OFF = "off"
PROTECTION_MODE_KEY = "SLIME_SECURITY_MODE"


def configure_official_protection(api):
    stage = os.getenv(APP_ENVIRONMENT_KEY, LOCAL_STAGE)
    default = PROTECTION_ON if stage in (SERVICE_STAGE, PRODUCTION_STAGE) else PROTECTION_OFF
    mode = os.getenv(PROTECTION_MODE_KEY, default)
    if mode not in (PROTECTION_ON, PROTECTION_OFF):
        raise ValueError("SLIME_SECURITY_MODE는 on 또는 off로 지정하세요.")
    if mode == PROTECTION_ON:
        try:
            from slime_security.game_http import OfficialGameProtection
        except ImportError as exc:
            raise RuntimeError("요청한 추가 HTTP 보호 모듈이 설치되지 않았습니다.") from exc
        api.add_middleware(OfficialGameProtection)
        api.state.official_chat = True
