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

## 247~251차 데이터 기반 규칙 검수

Python 엔진 1.54.0을 기준으로 검증했다. 서버는 배포본과 플레이어 상태를 선택하고, 엔진은 전달받은 규칙을 실행한다. 서버가 권한과 명령 중복을 검사하고 결과를 저장한다.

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

야외 통행 제한과 배치물은 별개다. 교량 상판이 열린 뒤에도 결계탑과 장식은 차단 칸으로 남고 차단 간선은 인접 이동 때 검사한다. 에셋의 조우 구역 범위는 지면과 상판으로 검증한다. 편집기의 나무 밑동은 편집 전용 차단 항목이다.

기존 공개 데이터로 1.49.0과 1.50.0을 비교해 야외 맵 25개의 지면 차단 좌표와 전장 143개의 지형·비용 사본이 일치함을 확인했다. 서버와 편집기가 같은 야외 범례 30종을 읽었을 때 24종은 통행, 6종은 차단으로 일치했다. 이 수량은 당시 비교 결과이며 신규 맵이나 타일의 제한이 아니다.

### 252~253차 정책 입력

서버는 성장 결제와 정찰 평가에 [같은 곡선과 제수](app/domain/player_precision.py)를 전달한다. 기존 제곱식과 제수 4를 유지한다. 탐색 원장의 선택 필드 `baseRange`와 `rangePerLevel`은 각각 0레벨 거리와 레벨당 증가량이다. 생략하면 서버가 각각 1을 제공한다. [호위 순위](app/escort_ai.py)는 체력 비율이 낮고 위협 수가 많은 순이며 엔진이 ID로 동점을 해소한다.

전투 생성 시 통행 가능한 타일의 양의 정수 `ap.baseCost`를 복사한다. 이동 미리보기와 명령은 기본 비용 합을 현재 AP로 제한한다. 자동 접근은 첫 칸을 현재 잔액으로 지불해야 한다. 이후 칸은 확정 추가 비용까지 차감한 초기 잔액과 이후 턴에 확보할 수 있는 AP 중 큰 쪽으로 기본 비용을 낼 수 있어야 한다. 최대치가 없는 구 저장본은 기존 첫 칸 검사만 적용한다. 추가 비용은 실행 시에만 추첨하므로 중간에 멈출 수 있다. 추첨 상태 없는 이전 전투는 한 칸에 1 AP를 유지한다.

### 256차 화면 표시 계약

플레이어 스냅샷의 `me.growthQuotes`는 능력치 전체와 각 스킬의 실제 성장 횟수와 다음 비용을 제공한다. 비용은 큰 정수도 표시할 수 있도록 십진 문자열로 전달한다. 결제 시 클라이언트 표시값을 신뢰하지 않고 재계산한다. 야외에서는 `me.exploration.options`의 자원별 거리와 성공률도 명령과 같은 정책으로 계산한다.

### 265~267차 전투 행동력

필드와 스토리 전투는 생성 시 장비 행동력 원장의 선택 필드 `basicAttackApCost`와 `guardApCost`를 양의 정수로 검증해 저장한다. 생략하면 각각 3 AP와 1 AP를 쓴다. 수동·자동 공격과 이동 후 예측은 전투에 저장된 비용을 사용하고 이전 전투의 기본 공격은 3 AP를 유지한다. 비용 필드가 없는 기존 AP 전투는 1 AP, AP 자체가 없는 전투는 기존 무료 방어를 유지한다. 수동 방어와 자동 호위는 같은 비용을 확인한다. 부족하면 수동 명령은 보호 관계를 바꾸기 전에 거절하고 자동 행동은 턴을 종료한다.

유닛의 `basicAttackAvailable`이 false면 수동 명령과 자동 패턴에서 기본 공격을 허용하지 않는다. 스킬 후보는 독립적으로 판정한다. 공격 명령은 사거리 안의 `targetId`를 지정하며 호위가 유효하면 미리보기의 `actualTargetId`가 피해를 받는다. 행동 기록에는 실제 피격자를 남긴다.

서버가 원장의 `carryOverAp`를 저장 버전 2(이월) 또는 1(초기화)로 변환하고 `recoveryBasisPoints`를 함께 저장한다. 회복률이 없는 저장본은 버전 2에서 50%, 나머지에서 100%를 적용한다. 엔진의 `recover_action_points`에는 회복률과 이월 여부만 전달한다.

기본 자동 접근은 공격 비용을 현재 잔액이나 이후 회복으로 충당할 수 있을 때만 선택한다. 초기화 전투는 한 턴의 회복량, 이월 전투는 내림 후 회복 가능 여부와 최대 AP를 본다. 명시적인 접근 패턴은 별도 이동 지시로 유지한다.

호위자는 적의 다음 행동 직전 잔액으로 공격과 스킬 위협을 계산한다. 선제 저지에서 명시한 이동 거리가 없을 때도 같은 잔액을 사용한다. 예측은 저장된 페널티와 난수 상태를 변경하지 않는다.

참가자 응답의 `tactics.guardApCost`와 `basicAttackApCost`는 행동별 비용이다. 아군의 `nextTurnAp`는 현재 잔액에서 추가 행동 없이 회복할 때의 예상 잔액이다. 페널티와 상한을 포함하며 이후 전투 행동에 따라 달라질 수 있다. 행동 기록의 `apCost`와 `apAfter`는 실제 차감액과 회복 전 잔액이다. 과거 기록에 없는 값은 추정하지 않는다.

### 262차 필드 경계 전달

`map.blocked`는 진입할 수 없는 칸이다. `map.blockedEdges`는 두 칸 사이를 양방향으로 막는 경계이며 각 항목에 `start`와 `end` 좌표를 담는다. 서버가 이동 명령을 검사할 때 쓰는 경계 집합으로 응답을 구성한다. 빈 배열은 경계 차단이 없음을 뜻한다. 필드의 고도 이동 규칙과 함께 이전 이동 버전에서 쓰는 `ramps`도 전달한다.

### 258~260차 표시와 실행의 일치

추첨 결과와 관계없이 목적지에 도달할 수 없다면 `movementOptions`와 `tactics.moves`에 `maxReachableSteps`를 제공한다. 이는 요청 경로에서 최대로 진행할 수 있는 걸음 수다. 전체 경로와 비용은 요청 기준으로 유지하되 도착 잔액과 도착 후 공격 범위를 제시하지 않는다. 마지막 칸에 진입한 뒤 잔액이 음수가 되는 경우는 정상 도착이다.

전술 이동에서 `cost`는 걸음 수, `apCost`는 목적지별 기본 AP의 합이다. 확정 추가 비용은 최소·최대 비용에만 합산하고 기대 비용에도 확률에 따라 반영한다. 추첨 상태가 없는 이전 전투는 한 칸에 1 AP를 유지한다.

야외 정찰의 `me.scouting.range`는 현재 레벨에서 열린 가장 긴 거리다. 이전 클라이언트를 위해 `ranges`도 제공한다. 탐색의 `skillAvailable`은 자원별 스킬 레벨 조건만 나타낸다. 거리 0은 현재 칸을 뜻하며 문해, FP, 안전지대 등의 조건은 별도로 검사한다. 명령은 화면의 값을 받지 않고 현재 상태로 다시 판정한다.

### 251차 후속 검수 (1.50.0 당시)

[정책 입력 테스트](tests/test_engine_policy_inputs.py)는 공개 설치본 하나에 두 가지 입력을 번갈아 전달한다. 아래 표는 입력만으로 바꿀 수 있는 값과 현재 구현이 고정한 동작을 구분한다. 고정 동작을 바꾸기 위해 기존 원장의 필드 의미를 재해석하지 않는다.

| 검토 영역과 서버 호출부 | 입력으로 확인한 차이 | 현재 경계와 변경 지점 |
|---|---|---|
| 성장·레벨 — [성장 명령](app/postgres_game_progression.py), [정찰](app/postgres_game_observation.py) | 비용 제수 4와 5에서 10번째 비용은 25와 20이다. 정찰 구간의 개방 레벨을 3에서 4로 올리면 3레벨 사거리는 6칸에서 2칸으로 바뀐다. | 서버가 성장 기준치와 잔고를 관리한다. 제수는 서버 코드에 있고 엔진의 단일·누적 비용은 같은 제곱식을 쓴다. 임의의 단계별 비용표는 별도 실행 방식이 필요하다. |
| 전투·스킬 — [피해 계산](app/domain/battle_stats.py), [스킬 선택](app/postgres_game_tactics.py) | 공격력 12, 방어력 2에서 위력 100%와 150%의 피해는 10과 16이다. 원거리 후보의 우선순위 값을 낮추면 가까운 후보보다 먼저 선택된다. | 서버가 스킬과 장비에 맞는 계수와 후보를 선택한다. 엔진은 공격과 방어를 각각 내린 뒤 차감하며 같은 우선순위에서는 거리와 ID 순으로 비교한다. |
| 탐색·호위 — [탐색](app/postgres_game_observation.py), [호위 판단](app/escort_ai.py) | 거리와 확률 상한을 바꾸면 같은 레벨에서 결과가 바뀐다. 최대 피해 4와 체력 3에서 고정 피해와 균등 추첨의 전투 불능 확률은 1과 1/2이다. | 탐색 거리의 기본식은 레벨에 1을 더한다. 호위 후보는 체력 비율, 위협 수, ID 순이다. 기본 거리 또는 정렬 순서 자체를 바꾸려면 엔진에 입력을 추가해야 한다. 교대·보호 여부는 서버가 정한다. |
| 제작·회복 — [재료 배정](app/postgres_game_production.py), [휴식 정산](app/player_rest.py) | 같은 재료에서 기여도에 따라 품질이 2에서 5/2로 바뀐다. 기한이 119초와 120초이면 회복은 1분과 2분이다. | 레시피·승급 기준·휴식 기한은 서버 입력이다. 슬롯별 평균과 분 단위 정산은 엔진에서 유지한다. 재고 차감과 시간 기록은 서버에 남긴다. |

[맵 정책 테스트](tests/test_movement_policy.py)와 함께 서버 루트에서 재검증할 수 있다.

```bash
.venv/bin/python -m unittest discover -s tests -p 'test_*policy*.py'
```

## 설치본 확인

저장소 루트에서 `.venv/bin/python -m slime_engine.verify_install vendor`를 실행하면 엔진 배포본과 현재 Python 설치 파일을 대조한다. 버전이 같아도 파일이 손상된 경우에는 `.venv/bin/python -m pip install --no-index --no-deps --force-reinstall ./vendor/slime_engine-*.whl`로 다시 설치하고 재검사한다. 이전 버전의 모듈이 남았다면 새 가상환경에서 의존성을 설치한다.

로컬 PostgreSQL 개발 환경에서는 `bash scripts/dev_game.sh check`로 엔진과 마지막 Setup 기록을 함께 확인한다. 이 명령은 DB에 연결하거나 서비스를 시작하지 않는다. 의존성이 바뀌면 API와 worker를 종료한 상태에서 개발 DB를 준비하고 `bash scripts/dev_game.sh setup`을 실행한다. 이 작업은 의존성 설치와 개발 DB 초기화를 포함한다. 기록 파일을 직접 고치지 않는다.

엔진을 갱신할 때는 `vendor/`에 Wheel, `SHA256SUMS`, `engine_distribution.py`를 함께 반영한다. 개발용 Setup은 가상환경을 만들기 전에 설치 목록과 배포본을 대조한다. 일반 설치가 같은 버전의 손상된 소스를 건너뛰면 해당 Wheel만 오프라인으로 한 번 재설치한다. 추가 소스가 있거나 재검사에 실패하면 콘텐츠 발행 전에 중단한다. `check`는 자동 복구하지 않으며 설치본과 기록 중 어디에서 실패했는지 표시한다.
