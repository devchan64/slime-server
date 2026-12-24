"""게임 API 배포 시 추가 HTTP 보호 정책을 선택한다."""
import os


def configure_official_protection(api):
    stage = os.getenv("APP_ENV", "local")
    default = "on" if stage in ("service", "prod") else "off"
    mode = os.getenv("SLIME_SECURITY_MODE", default)
    if mode not in ("on", "off"):
        raise ValueError("SLIME_SECURITY_MODE는 on 또는 off로 지정하세요.")
    if mode == "on":
        try:
            from slime_security.game_http import OfficialGameProtection
        except ImportError as exc:
            raise RuntimeError("요청한 추가 HTTP 보호 모듈이 설치되지 않았습니다.") from exc
        api.add_middleware(OfficialGameProtection)
        api.state.official_chat = True
