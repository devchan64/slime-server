"""서비스 공용 규칙 오류. 기존 위치의 이름·키워드 인자 계약을 유지한다."""


class RuleError(Exception):
    def __init__(self, code, message, status=409, *, messages=None):
        self.messages = messages
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


def require(ok, code, message, status=409):
    if not ok:
        raise RuleError(code, message, status)
