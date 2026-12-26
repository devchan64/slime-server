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

## 247차 이후 정비 계획

247~248차에 Python 엔진 1.50.0과 서버의 통행 정책 입력을 연결했다. 아래 표는 저장소별 검증 기준이다.

### 기준 사례 — 맵별 이동 제한

1. 서버가 잠근 맵 버전과 이동 비용 원장을 읽는다. [지형 비용 로더](app/terrain_costs.py)의 `release_costs`가 원장 데이터를 엔진에 넘긴다. [월드 구성](app/postgres_game_world.py)의 `field_cells`는 지면, 교량과 배치물의 영향을 합쳐 통행 가능 칸을 만든다.
2. [필드 이동](app/field_movement.py)의 `can_step`은 지형, 출발·목적지, 통행 가능 칸과 차단 간선을 엔진에 전달한다. `terrain.permits_field_step`이 이동 가능 여부를 판단한다. 서버가 같은 지형 조건을 다시 구현하지 않는다.
3. [이동 명령](app/application/field_move.py)은 채널과 요청 간격을 확인하고 이동 거부를 `UNREACHABLE`로 전달한다. 통행이 허용되면 휴식 정산, 비용 처리, 위치·버전 갱신과 조우 처리를 진행한다.

1.49.0에서는 `field_cells`가 엔진의 `FIELD_BLOCKED_TILES`를 다시 입력으로 전달한다. 엔진의 `read_terrain_costs`도 이 목록으로 원장의 `walkable` 값을 검사하고 `MOVEMENT_TILES`로 필수 타일을 정한다. 1.50.0부터 서버는 `blocked_tiles=None`으로 배포본의 통행 플래그를 선택한다. 누락된 타일과 모순되는 비용은 계속 거부한다. 월드가 보유한 같은 표에서 야외 차단 목록과 전투 AP를 가져온다. 맵별 차단 좌표, 배치물과 간선은 별도로 적용한다. 기존 명시적 전장 형식의 장애물 코드와 출발 위치 검증은 유지한다.

### 권장 순서와 완료 조건

| 차수 | 대상 | 검증할 결과 |
|---|---|---|
| 247차 | 엔진의 지형 정책 입력과 호환 기본값 | 동일 좌표에 서로 다른 통행 정책을 적용한다. 기존 호출은 이전 결과를 유지하고 명시한 빈 차단 목록은 기본값으로 대체되지 않는다. |
| 248차 | 서버의 월드 생성·비용표·전투 입력 | 같은 배포 버전에서 타일 정의와 통행·비용 데이터를 구성한다. 누락, 중복, 차단 타일에 부여한 비용은 월드 생성 전에 거부한다. |
| 249차 | 에셋 서비스의 맵 검증과 배포본 | 교량 상판은 지면 차단만 해제한다. 상판 위 배치물 및 차단 간선은 유지되는지 확인한다. |
| 250차 | 워크플로 맵 편집·미리보기와 배포본 | 편집기 전용 제한을 구분하고 공통 입력의 통행 결과를 서버와 대조한다. 설치된 엔진과 배포 파일을 검증한다. |

각 차수에서 변경 전후의 공개 API, 오류와 저장 결과를 비교한다. 이동 거부 시 위치·잔액·난수 상태가 바뀌지 않는지, 허용 시 비용이 한 번만 반영되는지 확인한다. 실제 정책 변경 없이 공개 예제와 메모리상의 대체 입력으로 검증한다.

이후 성장·레벨, 전투·스킬, 탐색·호위, 제작·회복 순으로 함수와 호출부를 함께 검토한다. 같은 엔진 버전에서 두 가지 정책을 실행해 보고, 데이터만 바꾸어야 할 때 엔진 수정이 필요한 지점을 기록한다. 이미 입력과 실행이 분리된 기능은 유지한다. 서버가 소유하는 권한 검사, 원장 선택, 재고 차감, 트랜잭션과 이벤트 발행은 서버에 둔다.

## 설치본 확인

저장소 루트에서 `.venv/bin/python -m slime_engine.verify_install vendor`를 실행하면 엔진 배포본과 현재 Python 설치 파일을 대조한다. 버전이 같아도 파일이 손상된 경우에는 `.venv/bin/python -m pip install --no-index --no-deps --force-reinstall ./vendor/slime_engine-*.whl`로 다시 설치하고 재검사한다. 이전 버전의 모듈이 남았다면 새 가상환경에서 의존성을 설치한다.

로컬 PostgreSQL 개발 환경에서는 `bash scripts/dev_game.sh check`로 엔진과 마지막 Setup 기록을 함께 확인한다. 이 명령은 DB에 연결하거나 서비스를 시작하지 않는다. 의존성이 바뀌면 API와 worker를 종료한 상태에서 개발 DB를 준비하고 `bash scripts/dev_game.sh setup`을 실행한다. 이 작업은 의존성 설치와 개발 DB 초기화를 포함한다. 기록 파일을 직접 고치지 않는다.

엔진을 갱신할 때는 `vendor/`에 Wheel, `SHA256SUMS`, `engine_distribution.py`를 함께 반영한다. 개발용 Setup은 가상환경을 만들기 전에 설치 목록과 배포본을 대조한다. 일반 설치가 같은 버전의 손상된 소스를 건너뛰면 해당 Wheel만 오프라인으로 한 번 재설치한다. 추가 소스가 있거나 재검사에 실패하면 콘텐츠 발행 전에 중단한다. `check`는 자동 복구하지 않으며 설치본과 기록 중 어디에서 실패했는지 표시한다.
