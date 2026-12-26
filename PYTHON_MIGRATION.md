# Python 호출 경로 전환

문서 버전: main

이 안내는 `slime_core`를 직접 가져오던 Python 코드에 적용한다. 호환 패키지를 제거한 서버에서는 이전 import가 실패한다. 서버 루트에서 `requirements.txt`를 설치한 뒤 아래 경로로 전환한다. 격자·전투 계산만 사용하는 독립 도구는 서버의 `vendor/`에 있는 Python Wheel만 설치해도 된다. `app.domain`을 사용하는 코드는 서버 패키지도 필요하다.

| 이전 모듈 | 새 모듈과 사용 범위 |
|---|---|
| `slime_core.battle_facing` | 방향 계산과 상수는 `slime_engine.facing`, `validate_visual_state`는 `app.domain.battle_facing` |
| `slime_core.battle_footprint` | `app.domain.battle_footprint` |
| `slime_core.battle_spawn_positions` | `slime_engine.spawn` |
| `slime_core.combat` | `slime_engine.combat` |
| `slime_core.field_points` | `app.domain.field_points` |
| `slime_core.game_states` | `app.domain.game_states` |
| `slime_core.health_precision` | `app.domain.health_precision` |
| `slime_core.movement` | `grid_distance`는 `slime_engine.geometry`, `permits_adjacent_step`은 `slime_engine.terrain` |
| `slime_core.player` | `app.domain.player` |
| `slime_core.player_precision` | `app.domain.player_precision` |
| `slime_core.rewards` | `app.domain.rewards` |
| `slime_core.routes` | `slime_engine.routes` |
| `slime_core.vitality` | `app.domain.vitality` |

테스트 대역은 함수가 실제로 변수를 읽는 모듈에 설치한다. 예를 들어 전투 시작 위치 추첨은 `slime_engine.spawn.BATTLE_POSITION_RANDOMIZER`를 교체한다. 기존 모듈을 거쳐 가져온 `copy.deepcopy`, `random.SystemRandom`, `collections.deque`, `datetime.datetime`, `math`는 표준 라이브러리에서 직접 가져온다.

호출부와 테스트 외에도 동적 import 문자열, 자동 다시 로드 경로, 이미지 복사 목록을 확인한다. 서버가 제공하는 HTTP API와 저장 데이터에는 Python 모듈 경로 전환을 위한 변환이 필요하지 않다.
