"""플레이어 상태 버전과 접속 스트림 커서의 변경 규칙."""

DATA = "data"
VERSION = "version"
HEAD = "head"
EPOCH = "epoch"
CHANNEL = "channel"


def advance_version(data: dict) -> None:
    """오프라인 정산처럼 스트림 없이 저장하는 변경에도 버전은 필요하다."""
    data[VERSION] += 1


def advance_cursor(player: dict) -> None:
    """이벤트가 없는 커서 증가분은 다음 조회에서 전체 상태로 복구한다."""
    player[HEAD] += 1


def advance_player(player: dict) -> None:
    """한 명령에서 상태 변경과 스트림 진행을 한 번씩 확정한다."""
    version = player[DATA][VERSION] + 1
    advance_cursor(player)
    player[DATA][VERSION] = version


def enter_channel(player: dict, destination: str) -> None:
    """채널 이동 직후 커서는 0이다. 이동 명령을 확정하면 1이 된다."""
    player[CHANNEL] = destination
    player[EPOCH] += 1
    player[HEAD] = 0
