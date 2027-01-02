# SLIME 커뮤니티 서버

문서 버전: main

공개 샘플 월드에서 계정을 만들고 이동·전투·탐사를 할 수 있다. `app/`의 API가 로그인과 플레이어별 권한을 확인하고 worker가 탐사 보상을 정산한다. 두 프로세스는 같은 SQLite 파일을 사용한다. 격자와 전투 계산은 `slime_engine`, 서버 게임 규칙은 `app/domain/`에 있다.

## 실행 환경 선택

처음 플레이할 때는 [빠른 시작](#빠른-시작)의 SQLite 샘플을 사용한다. 워크스페이스 `slime.sh`의 game-db·worker·api는 [로컬 개발용 PostgreSQL](#로컬-개발용-postgresql-게임-실행)을 사용한다. 두 API의 기본 포트는 18080이며 계정과 저장 데이터는 분리된다. 개발용 명령 목록은 이 폴더에서 `bash scripts/dev_game.sh --help`로 확인한다.

신규 설치는 [빠른 시작](#빠른-시작)부터 진행한다. 아래 원장 검사와 발행은 샘플 실행에 필요하지 않다. Python 모듈 예시는 저장소 루트에서 의존성을 설치한 가상환경을 활성화하고 실행한다.

## 서버 코드를 처음 읽을 때

한 요청의 정상 처리와 재시도를 함께 따라간다. SQLite 샘플은 PostgreSQL 연결이나 별도 저장소 없이 실행된다.

| 확인할 동작 | 처음 읽을 함수 | 저장과 실패 처리 |
|---|---|---|
| SQLite 탐사 | `app/community_world.py`의 `submit_exploration`, `settle_next_exploration` | 접수 시 보상액을 고정한다. worker가 영수증과 잔고를 함께 정산한다. |
| PostgreSQL 이동 | `app/application/field_move.py`의 `move_player` | 세션과 플레이어를 잠근 다음 영수증을 확인한다. 새 요청만 채널을 잠그고 이동 비용과 조우를 처리한다. |
| 전투 | `app/application/encounters.py`의 `execute`, `app/application/battle_turn.py`의 `perform` | 명령 종류에 따라 플레이어 또는 전투 버전을 확인한다. 자동전투도 같은 턴 처리 규칙을 사용한다. |
| 조회와 복구 | `app/application/player_view.py`의 `snapshot`, `app/application/save_slots.py`의 `lock_approved_restore_payload` | 공개 상태와 복구 자료는 별도로 만든다. 승인된 복구 자료를 잠그는 함수는 재산을 변경하지 않는다. |
| 주기 작업 | `app/postgres_worker.py`의 `run`, `app/application/worker_jobs.py`의 `advance_channel` | 선점한 작업의 임대와 채널 버전을 확인한다. 실패하면 해당 트랜잭션만 되돌린다. |

서버 도메인은 표준 라이브러리와 `slime_engine`만 사용한다. 기존 `slime_core` 호출은 [Python 모듈 전환 안내](PYTHON_MIGRATION.md)에 따라 변경한다. HP와 능력치의 원본은 0.01 단위이며 정수 프로필의 초기 HP는 `starting_health`로 계산한다. `app/application/`은 처리 순서를 정하고 `app/repositories/`는 호출자가 연 연결을 사용한다. 같은 명령의 상태·영수증·이벤트를 따로 커밋하지 않는다.

재전송 규칙을 변경할 때는 요청 필드 순서와 기본값 생략 여부를 먼저 확인한다. 이동과 전투는 저장한 응답을 돌려준다. 파티와 관전은 같은 요청인지 확인한 뒤 최신 상태를 조회한다. 대리 사냥은 일반 명령이 정리된 뒤에도 별도 영수증을 조회한다.

오픈월드 처치 기록을 사용하는 전투의 정산은 `app/battle_settlement_random.py`에서 전투의 비공개 시드로 드롭·분실, 지원 분배, 참가자별 도주 체력 판정을 재현한다. 각 단계에서 추첨기를 한 번만 생성한다. 지급 실패로 트랜잭션이 롤백되면 같은 전투 입력으로 다시 추첨하고, 커밋된 요청은 영수증을 반환한다.

`python -m unittest discover -s tests`로 SQLite와 의존 방향을 검사한다. 함수 안에서 가져온 모듈도 순환 검사에 포함된다. Docker가 있으면 `bash scripts/test_postgres.sh`로 임시 PostgreSQL에서 권한, 중복 요청, 동시 실행과 롤백을 검증한다.

### PostgreSQL에서 로그인 후 캐릭터가 달라 보일 때

[계정 조회](app/application/characters.py)의 `me`는 `lock_session`에서 받은 계정 ID로 선택 캐릭터를 찾습니다. 선택된 스토리 캐릭터가 있으면 `lock_roster`를 거쳐 응답의 `user_id`를 플레이어 ID로 바꿉니다. 없으면 세션의 ID를 그대로 돌려줍니다.

[세션 처리](app/application/sessions.py)의 `selected_roster`는 소유 캐릭터를 ID 순으로 잠그고 대여 접속 기록도 갱신합니다. 재조회 문제를 추적할 때는 선택 전후 응답과 호출자의 트랜잭션 종료 지점을 함께 확인합니다.

## 게임 데이터

SQLite 샘플은 계속 `config/community-*.yaml`을 사용한다. `ledger/`에는 도시, 아이템, 몬스터, 스킬 등 게임 원장의 이관본이 있다. 아직 SQLite 샘플에 이 데이터를 자동 적용하지 않는다.

저장소 루트에서 `python -m app.game_ledger`로 관리 ID 중복과 includes 파일 참조를 검증한다. Docker 이미지도 빌드 중 같은 검사를 실행한다. 플레이 규칙 간의 의미 검증과 PostgreSQL 서버 기동은 별도 검증 대상이다.

```python
from app.game_ledger import load_game_ledger

documents = load_game_ledger()
cities = documents["config.cities.index"]["includes"]["cities"]
```

## 게임 데이터 발행

공개 게임 데이터의 배포 입력은 이 저장소가 관리한다. `deploy/game-ledger.json`에 승인한 상대 경로와 관리 ID만 등록한다. 새 문서를 추가할 때는 공개 범위와 본문을 검토한 뒤 목록도 변경한다. 후원·미리보기·운영 자료는 이 목록에 넣지 않는다.

```bash
python -m app.content_release
python -m app.content_release --publish
```

첫 명령은 원장 목록, 관리 ID, 참조, 샘플 설정과 스토리 연결을 검사하고 경로별 SHA-256으로 콘텐츠 지문을 계산한다. 두 번째 명령은 원장, 승인 목록, 샘플 설정, 스토리 실행본과 맵 잠금을 `.local/releases/<지문>.zip`에 저장한다. 기존 파일의 내용이 다르면 덮어쓰지 않는다. ZIP은 데이터 보관용이다. 이미지 빌드는 동일한 저장소 입력을 검증하며 ZIP을 자동 배포하지 않는다.

전환 기간에는 편집 DB를 가리키는 별도 DB 환경 변수와 읽기 전용 계정으로 `python -m app.content_release --check-db --publish`를 실행할 수 있다. 현재 카탈로그가 지정한 버전의 원장 본문과 관리 ID를 대조한다. 미발행 초안이나 스토리의 작성 원고는 검사 대상에서 제외한다. 실행 서버에는 편집 DB 연결이 필요하지 않다. DB 편집·종료 발행이 전환될 때까지 원장 사본을 직접 수정하지 않는다.

### 분리한 개발 DB에서 게임 원장 편집

`app.content_editor`는 개발용 편집 DB에만 연결한다. PostgreSQL 환경 변수는 아래의 DB 설정과 같으며 게임 API와 worker는 편집 계정을 사용하지 않는다. 기존 편집 프로세스가 쓰는 DB를 직접 지정하지 않는다. 게임 스키마가 있으면 편집을 거부한다.

1. 기존 개발 DB의 `content` 스키마를 전용 빈 DB로 복원한다. 원본 쓰기가 계속되는 동안 복원본은 검수 전용이다. 편집 주체를 바꾸려면 기존 쓰기와 종료 발행을 마치고 최종 스냅샷으로 다시 대조한다.
2. 전용 스키마 소유자가 `python -m app.content_editor initialize`를 한 번 실행한다. 승인 목록의 관리 ID와 파일 본문이 DB와 일치해야 한다. 실행 계정에는 스키마 사용, 두 개발 테이블과 두 편집 테이블 조회, 개발 문서와 영수증 추가, 카탈로그와 편집 상태 갱신 권한이 필요하다.
3. `python -m app.content_editor status`로 리비전과 발행 지문을 확인한다. 다음 명령에서 경로는 `deploy/game-ledger.json`의 키다. read는 새 파일만 만들고 리비전과 이전 해시를 출력한다. 후보를 편집한 후 한 요청에 하나의 UUID를 사용한다.

```sh
python -m app.content_editor read "$LEDGER_PATH" "$CANDIDATE"
python -m app.content_editor edit "$LEDGER_PATH" "$CANDIDATE" \
  --revision "$REVISION" --previous "$PREVIOUS" --request "$REQUEST_UUID"
```

성공한 편집은 DB 커밋 후 종료 전에 `.local/editor-releases/`에 승인된 실행 입력만 ZIP으로 발행한다. 발행 실패 시 `published`가 비어 있다. 동일 요청을 재전송하거나 `python -m app.content_editor flush`로 발행만 재시도할 수 있다. 같은 요청 ID에 다른 내용을 보내거나 DB·기준 파일이 별도로 변경되면 멈춘다. Git 원장과 운영 배포본은 자동 교체하지 않는다. 대사 초안과 미리보기는 기존 전용 편집 경로를 사용한다.

## 스토리 실행본과 맵 잠금

필드 스토리의 로컬 실행 입력은 `.local/<편 ID>-story.json`과 `.local/story-fields/<편 ID>.json`이다. 공개 샘플은 이 파일이 없어도 실행된다. 장면 전체에 그림 한 장을 쓰는 경우 기존 `lines`와 단일 삽화 ID를 유지한다.

단일 장면이나 프레임에 `"picture": "hold"`를 지정하면 직전 단계의 그림과 대체문을 유지한다. 성공한 진행 입력에서만 `heldPicture`에 출처를 기록한다. 가람은 기존 그림 키를 사용하고 필드 대본은 작품별 진행에 장면과 해당 프레임 키만 기록한다. 연속 유지, 재접속, 합류에서도 이 출처를 사용한다. 출처를 모르는 구판 저장이나 글 전용 단계 직후에는 삽화를 숨긴다. 마지막 발화 전용 그림은 다음 단계로 넘기지 않는다.

개별 발화의 `picture`에는 `text-only` 또는 해당 장면에 등록된 그림 ID를 쓴다. 필드 발화에 그림 ID를 쓸 때는 `alt`도 지정한다. 서버는 선택한 발화에만 `traceLines[].propImage`로 URL과 대체문을 전달한다. 다음 발화는 다시 단계 기본값을 따른다. 트레이스는 별도 장면 사전을 읽으며 그림을 명시하지 않은 장면에서는 기존 지도 배경을 유지한다.

한 장면에서 그림을 바꿀 때는 시작 키 `entry`와 단계별 `frames`를 지정한다. 각 단계에는 `lines`, 현행 삽화 ID `art`, 대체문 `alt`를 둔다. 별도 입력이 없는 단계는 `CONTINUE`로 `next`에 진행하고, 다음 단계가 없으면 장면을 마친다. `options`가 있으면 서버가 보낸 행동만 선택할 수 있다. `requires`의 관측을 모두 확인해야 해당 행동이 나타나며, `feedback`을 받은 경우 현재 그림과 진행 위치를 유지한다. 저장에는 현재 단계 키와 방문한 단계 키를 쓴다. 화면에 표시하는 문장과 그림 번호는 저장 키에서 제외한다.

등록한 그림을 보존하면서 글만 보여 줄 단계는 해당 프레임에 `"picture": "text-only"`를 지정한다. `art`와 `alt`는 그대로 두고, 도착 후 응답은 `textOnly: true`와 화자·본문·선택지를 전달한다. 글을 읽는 동안 삽화와 그 삽화에 연결된 소품은 숨긴다. 다음 단계는 자체 표시 설정을 따른다.

에셋과 실행 대본을 준비한 뒤 `python -m app.field_story_art`로 `.local/field-story-art.lock.json`을 발행한다. 여러 컷이 있는 장면의 잠금 값은 허용하는 삽화 ID 목록이다. 표시 순서는 대본이 결정한다. 등록 장면·해시가 다르거나 필요한 그림이 누락되면 이전 잠금을 보존한다. 새 전용 지역은 채널 초기화와 게임 API의 재기동이 필요하다.

`ledger/story/`에는 공개 스토리 실행본을 둔다. 이 JSON은 편집 DB의 YAML 관리 ID 목록과 별도로 검증한다. 새 배포 ZIP은 실행본의 새 경로를 사용하므로 발행 지문이 달라진다. 편집 기준본은 모든 파일의 내용이 동일하고 실행본 경로만 바뀌었다면 이전 지문도 인식한다. worker 준비 상태는 경로 이동만으로 달라지지 않는다.

`ledger/story/garam-main.json`은 오프닝부터 에필로그 413번 장면까지 재생할 수 있는 서버 실행 데이터다. 이전 실행본에서 33번 장면을 마친 저장은 선택을 유지한 채 편성 확인부터 이어진다. 69번 장면의 기존 완료 저장은 정착 현장으로 이어진다. 선택과 합류 직전 삽화는 저장된 경로를 따른다. 실행본은 발행 입력에서 생성한 사본이며 직접 편집하지 않는다.

SC0003에서 수레 연출을 마치면 첫 짐을 이슬온까지 호위한다. `app/first-hunt-main.json`은 편집 대본의 첫 호위 대사 61줄을 구간별로 묶은 실행 자료다. `app/story_first_hunt.py`가 기존 도착 단계 안에서 이동과 실제 사냥·수업·학습 결과를 대조한다. 새 대사를 포함하는 개발 DB에서는 동일한 구간 순서로 나눠 읽고, 마지막 다섯 줄만 결계탑에서 재생한다. 대사를 추가하거나 삭제할 때는 구간별 줄 수와 순서를 함께 검증한다. 이미 탑 도착 단계로 넘어간 저장은 그대로 이어진다.

`app.story_release.load_release()`는 장면 정의와 컴파일된 그래프를 반환한다. `app.story_engine`은 현재 화면 투영, 선택, 저장 위치 복원과 중복 요청 처리를 담당한다. 전투 결과와 이동·상호작용 승인은 게임 서버가 판정한 이벤트만 전달한다. 이 실행본은 SQLite와 PostgreSQL 커뮤니티 샘플의 플레이 진행을 자동으로 변경하지 않는다.

`map-data.lock.yaml`은 맵 원본에 대한 소비자 잠금이다. 맵과 삽화 원본은 에셋 저장소에서 관리한다. 첫 명령은 서버 파일만으로 실행된다. 두 번째 명령에는 원본이 있는 저장소의 루트를 지정한다.

```bash
python -m app.story_release
python -m app.story_release --assets ../slime-assets
```

PostgreSQL 게임 이미지는 빌드 중에 장면 연결과 잠금 참조를 검증한다. 원본 검사는 아래처럼 필요한 디렉터리만 읽기 전용으로 마운트한다.

```bash
docker run --rm --network none \
  -v "$PWD/../slime-assets/assets/maps:/data/assets/maps:ro" \
  -v "$PWD/../slime-assets/assets/story/illustrations:/data/assets/story/illustrations:ro" \
  -v "$PWD/../slime-assets/assets/story/portraits:/data/assets/story/portraits:ro" \
  -v "$PWD/../slime-assets/ledger/catalog:/data/ledger/catalog:ro" \
  slime-postgres-game:local python -m app.story_release --assets /data
```

### 장면 삽화 한 점 갱신

이미 공개된 장면에서 같은 번호의 삽화를 채택한 뒤 사용한다. 발행된 에피소드 팔레트, 소비자 잠금, 에셋 등록부를 준비한다. 편집 DB 연결은 필요 없다.

```sh
python -m app.story_picture cs-garam-ep01-art-006-main \
  --palette "$PALETTE" --locks "$LOCKS" --catalog "$CATALOG" --assets ../slime-assets
```

기본 실행은 변경할 장면과 삽화 키, 새 해시를 표시한다. 같은 명령에 `--apply`를 붙이면 기존 해시의 교체 이력과 원본 바이트를 확인하고 검증된 실행본을 원자적으로 교체한다. 이미 반영된 경우 파일을 다시 쓰지 않는다. 이 명령은 원장 발행이나 원격 배포를 수행하지 않는다.

한 장면의 한 곳에만 연결된 삽화는 `--alt "수로 옆으로 흙길이 이어진다."`를 추가해 대체 설명도 갱신할 수 있다. 이미지와 설명을 함께 변경하거나 기존 main의 설명만 고칠 수 있다. 빈 설명과 여러 곳에서 공유하는 삽화의 일괄 설명 수정은 거부한다.

PostgreSQL 게임 API는 다음 요청부터 변경된 삽화와 대체 설명을 읽는다. API와 worker에 이 버전을 함께 적용하면 이후 삽화·설명 변경만으로는 재시작할 필요가 없다. 배포본 전체 해시는 그대로 검증하고, 준비 상태를 비교할 때만 장면 삽화 버전과 파일 정보, 대체 설명의 차이를 허용한다. 모든 API 프로세스에서 새 에셋 파일과 실행본에 접근할 수 있어야 한다. 잘못된 교체는 로그에 남기고 직전 실행본을 유지하며 5초 뒤 요청부터 재확인한다. 대본·진행 구조 변경과 오프닝 단계 교체는 대상에서 제외한다.

## 빠른 시작

서버만 실행하려면 이 저장소와 Docker Compose 또는 Python 3.12 환경을 준비한다. 웹에서 플레이하려면 같은 상위 디렉터리에 `slime-frontend/`와 `slime-assets/`도 둔다. 공식 자격 증명은 필요 없다. 아래 두 실행 방법 중 하나를 선택한다. 계정 생성 시 비밀번호는 12~256자로 입력한다.

### Docker Compose

```bash
docker compose up --build -d
docker compose ps
docker compose exec api python -m app.community_accounts /var/lib/slime/world.sqlite3 visitor
```

계정은 최초 한 번 생성한다. 기본 API 주소는 `http://127.0.0.1:18080`이다. 호스트 포트는 `SLIME_API_PORT`로 바꿀 수 있다. 두 서비스는 `world-data` 볼륨을 공유하며 `docker compose stop`으로 중지한다.

### Python

저장소 루트에서 첫 번째 터미널로 계정을 만들고 API를 시작한다. 기존 계정으로 다시 실행할 때는 `app.community_accounts` 명령을 생략한다.

```bash
python3 -I -S -B vendor/engine_distribution.py requirements.txt
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python -I -S -B vendor/engine_distribution.py requirements.txt --repair
python -I -B -m slime_engine.verify_install vendor
mkdir -p -m 700 .local
export SLIME_DATABASE_PATH="$PWD/.local/community.sqlite3"
python3 -m app.community_accounts "$SLIME_DATABASE_PATH" visitor
python3 -m uvicorn app.community_api:create_community_api --factory --host 127.0.0.1 --port 18080
```

두 번째 터미널에서도 같은 저장소 루트에서 실행한다.

```bash
export SLIME_DATABASE_PATH="$PWD/.local/community.sqlite3"
.venv/bin/python -m app.community_worker
```

API 시작 로그와 worker 프로세스를 확인한 뒤 [웹 클라이언트와 저장 확인](#웹-클라이언트와-저장-확인)으로 이동한다. 종료할 때는 두 터미널에서 각각 Ctrl+C를 누른다. 다음 실행은 같은 DB 경로를 두 터미널에 다시 export하고 첫 터미널에서 가상환경을 활성화한 뒤 API와 worker 명령만 반복한다. Docker 볼륨과 호스트 SQLite 파일은 별개다.

## PostgreSQL 공통 스키마

기본 API와 worker는 SQLite 샘플을 사용한다. PostgreSQL 17에서 게임 테이블 54개, 자체 운영 인증 테이블 2개와 별도 적용 이력 `game_meta.migrations`를 준비할 수 있다. 마이그레이션에는 계정 발급, 운영 권한 부여, 월드 생성, 게임 규칙에 따른 플레이어 상태 보정이 포함되지 않는다. 기존 서비스의 전체 준비 상태를 나타내는 `game.schema_version`은 기록하지 않는다.

### 격리 검사

가상환경을 활성화하고 Docker를 실행한 상태에서 다음 명령을 사용한다. 검사 스크립트는 임시 PostgreSQL 컨테이너를 만들고 종료 시 제거한다.

```bash
python -I -S -B vendor/engine_distribution.py requirements.txt
python -m pip install -r requirements-postgres-test.txt
python -I -S -B vendor/engine_distribution.py requirements.txt --repair
python -I -B -m slime_engine.verify_install vendor
bash scripts/test_postgres.sh
```

### 마이그레이션 실행

빈 개발 DB 또는 복구 가능한 복제본에서 먼저 실행한다. 기존 DB에서는 API와 worker 쓰기를 중단하고 백업을 확보한다. 이전 캐릭터 열과 저장본을 플레이어 형식으로 바꾸며 기존 열을 제거할 수 있다. 전환 이후에는 이전 형식을 쓰는 프로세스를 다시 연결하지 않는다.

DB 소유자 또는 필요한 DDL 권한이 있는 마이그레이션 전용 계정으로 실행한다. 환경 변수에 접속 대상과 비밀번호 파일 경로를 명시한다.

```bash
export DB_HOST=127.0.0.1 DB_PORT=15432 DB_NAME=slime_test DB_USER=slime
export DB_PASSWORD_FILE=/path/to/database_password
python -m app.db
```

Docker로는 `docker build --target postgres-migrate -t slime-postgres-migrate .`로 별도 이미지를 만든다. 실행 시 컨테이너에서 접근 가능한 DB 주소와 위 환경 변수를 전달하고 UID 10001이 읽을 수 있는 비밀번호 파일을 읽기 전용으로 마운트한다.

`app/migrations/`의 SQL은 번호 순서로 한 트랜잭션에서 실행한다. 저장본 충돌이나 적용 이력 불일치가 발생하면 중단한다. 적용한 파일은 수정하지 않고 새 SQL 파일을 추가해 `app.db.MIGRATIONS`에 등록한다. 재실행 시 적용 건수가 0이면 이력과 파일이 일치한다. 이는 테이블의 수동 변경까지 검사하지 않는다.

## PostgreSQL 자체 운영 인증

`python -m app.db`는 등록된 SQL 중 아직 적용하지 않은 파일을 순서대로 실행한다. 004는 자체 인증을, 005는 계정별 의상 보관을 추가한다. 계정 생성은 서버 관리자 CLI에서 수행한다. 기존 외부 인증 계정과 동일한 로그인 이름을 입력해도 별도 계정 ID가 발급된다. 외부 토큰 검증과 개발자용 로그인은 이 API에 포함하지 않는다.

계정 배경음 음량을 사용하려면 020 마이그레이션을 적용하고 아래 역할 권한을 다시 부여한다. 인증된 `GET /v1/account/music-volume`은 기본값 `{"volume":30}` 또는 계정의 저장값을 반환한다. 같은 경로에 `POST`로 0~100 사이 정수를 보내면 모든 캐릭터에 적용된다. 예를 들어 `{"volume":0}`은 음소거를 저장한다.

마이그레이션 계정의 DB 환경 변수로 아래 명령을 실행한다. `slime_auth`는 DB 관리자가 미리 만든 별도의 LOGIN 역할이어야 한다. 기존 권한을 회수하지 않으므로 게임 DB 소유자나 관리자 역할을 재사용하지 않는다.

```bash
python -I -S -B vendor/engine_distribution.py requirements.txt
python -m pip install -r requirements.txt -r requirements-postgres.txt
python -I -S -B vendor/engine_distribution.py requirements.txt --repair
python -I -B -m slime_engine.verify_install vendor
python -m app.postgres_accounts --grant slime_auth
python -m app.postgres_accounts --create visitor
```

인증 API를 실행할 때는 DB 계정과 비밀번호 파일을 전환한다.

```bash
export DB_USER=slime_auth DB_PASSWORD_FILE=/path/to/auth_database_password
python -m uvicorn app.postgres_auth_api:create_auth_api --factory --host 127.0.0.1 --port 18082
```

Docker 이미지는 `docker build --target postgres-auth -t slime-postgres-auth .`로 만든다. 위 DB 설정과 읽기 전용 비밀번호 파일을 전달한다. 컨테이너 내부 포트는 18080이다.

| POST 경로 | 요청 | 결과 |
|---|---|---|
| `/v1/auth/community/login` | JSON 필드 `login_name`, `password` | 계정 ID, 접속 토큰, 유효 기간 3600초 |
| `/v1/auth/session` | Authorization 헤더의 Bearer 토큰 | 계정 ID와 세션 세대 |
| `/v1/auth/logout` | Authorization 헤더의 Bearer 토큰 | 세션 폐기 후 HTTP 204 |

계정마다 최신 세션 하나만 유지한다. 재로그인, 차단 또는 비밀번호 변경으로 이전 세션은 무효화된다. 로그인은 게임 플레이어를 생성하지 않는다. 계정 세대와 플레이어 세대는 별도로 관리한다. 게임 작업에서 선택된 플레이어의 소유권을 확인하려면 게임 테이블 조회 권한이 있는 연결에서 `require_player`를 호출한다. 인증 전용 역할에는 게임 테이블 접근 권한을 부여하지 않는다.

## PostgreSQL 공개 게임 API와 worker

플레이어 상태의 `me.longswordEquipped`는 내구도가 남은 롱소드를 주무기에 장착하면 `true`입니다. 이 값은 슬롯 안내에만 사용하며, 이전 응답에 값이 없으면 기존 장비 조건 안내를 유지합니다.

오픈월드 클라이언트는 다음 선택 필드를 사용할 수 있습니다.

- `me.personalMarkers`의 유인향에는 `{"definitionId":"monster-incense","radius":2}`가 추가됩니다. 표식의 `mapId`는 현재 채널 ID와 비교하며 만료 시각부터 표시하지 않습니다.
- 단독 승리 결과의 `dissection`에 `{"usableLevel":1,"knifeBonus":true}`가 있으면 일반 공격으로 처치한 대상의 재료 보존 판정에만 1레벨을 더했습니다. 숙련도와 획득률은 그대로입니다.
- 도시 수리 계약 목록은 소유 장비의 표시명을 확인할 수 있을 때 `quote.definitionSnapshot`에 `name`과 `englishName`을 제공합니다. 표시명이 없으면 계약 종류만 표시합니다.

전투 기록의 `battle.log[].actionId`는 시전한 액션을 식별합니다. 회복 스킬의 선택 필드 `healing`은 최대 체력 제한을 적용한 실제 회복량(HP)입니다. 예를 들어 체력이 9/10에서 10/10이 되면 `{"actionId":"healing_weave","healing":1}`로 기록합니다. 이전 기록에 값이 없으면 회복량을 표시하지 않습니다.

`postgres-game` 이미지는 자체 인증 API와 공개 샘플 월드를 함께 제공한다. SQLite 샘플과 같은 HTTP 경로를 사용한다. 플레이어와 전투, 탐사 명령은 PostgreSQL에 저장한다. 맵과 전투 설정은 이미지에 포함된 `config/community-*.yaml`에서 읽는다. 게임 원장을 사용하는 채널은 아래 게임 월드 절차로 초기화한다.

### DB 준비

앞의 PostgreSQL 마이그레이션을 적용한 별도 게임 DB에서 실행한다. DB 관리자가 권한 없는 LOGIN 역할 두 개를 만든 뒤 마이그레이션 계정으로 다음 명령을 실행한다. 이미 만든 플레이어 계정이 있으면 계정 생성은 생략한다.

```bash
python -m app.game_roles --api sample_api --worker sample_worker
python -m app.postgres_accounts --create visitor
```

기존 설치에서는 API와 worker 교체 전에 `python -m app.db`로 019 마이그레이션을 적용하고 위의 역할 권한 명령을 다시 실행한다. 도시 물가지수 보충 테이블은 API가 조회하고 worker가 조회·추가한다. 도시 등록 원장을 갱신한 뒤에는 동일한 배포본을 두 서비스에 적용한다. worker는 시작할 때와 이후 약 60초마다 당일 집계에서 빠진 도시를 확인한다. 이미 확정한 가격은 다음 한국 시간 04시까지 유지한다.

API 역할은 인증과 월드 작업을 함께 수행한다. worker에는 인증 테이블 접근을 부여하지 않는다. 기존 권한을 회수하지 않으므로 전용 역할을 사용한다. 비밀번호 파일은 각 컨테이너의 UID 10001이 읽을 수 있게 준비한다.

### 실행

`DB_HOST`에는 컨테이너에서 접근 가능한 PostgreSQL 주소를 지정한다. Compose 구성은 외부 DB를 사용한다.

```bash
export DB_HOST=db.example.org DB_PORT=5432 DB_NAME=slime_test
export GAME_API_USER=sample_api GAME_WORKER_USER=sample_worker
export GAME_API_PASSWORD_FILE=/path/to/api_password
export GAME_WORKER_PASSWORD_FILE=/path/to/worker_password
docker compose -f compose.postgres.yaml build api
docker compose -f compose.postgres.yaml up -d --no-build --wait
docker compose -f compose.postgres.yaml ps
```

기존 설치에도 `python -m app.game_roles --api sample_api --worker sample_worker`를 다시 적용해 worker 상태 테이블 권한을 추가한다. 이 작업은 이미지 교체 전에 마친다. API와 worker는 같은 콘텐츠 입력으로 빌드한다. worker는 약 2초마다 지문과 로더 버전을 기록한다. `GET /readyz`는 최근 10초 내 일치하는 공개 worker가 있고 다른 버전의 공개 worker가 없을 때 HTTP 200을 반환한다. DB 접속 실패, worker 부재 또는 버전 혼재 시 503을 반환한다. 준비 상태는 배포 확인용이며 게임 요청을 직접 차단하지 않는다.

기본 접속 주소는 `http://127.0.0.1:18083`이다. 계정으로 로그인하고 `GET /v1/community/world`를 호출하면 전용 채널과 플레이어가 생성된다. 채널의 저장 설정이 배포 설정과 다르거나 기존 플레이어 형식이 다르면 요청을 거부한다. 기존 채널을 유지한 채 새 샘플 설정을 시험하려면 별도 DB를 사용한다.

탐사 응답을 받지 못하면 같은 requestId와 revision으로 재요청한다. worker는 작업 소유권과 채널 버전을 확인한 뒤 보상과 영수증을 함께 커밋한다. 처리 도중 종료된 작업은 선점 기한이 지난 뒤 다른 worker가 인수할 수 있다. 정산 전에는 이동과 공격을 거부한다.

### 오픈월드 승계 장애 처리

기본 배포 상태는 `PREPARING`이다. 아래 명령은 서비스를 개방하지 않는다. 마이그레이션 015 적용 후 운영 장애로 승계 선택이 불가능했던 계정에만 사용한다. 게임 API와 worker는 장애 기록을 수정할 수 없다. 관리용 DB 연결을 사용하며, 해당 월드와 대상 시즌의 **내부 ID**, 계정 ID, 사고 번호를 확인한다. 연도별 관리번호는 표시용이다.

```bash
python -m app.choice_outage_admin open --world "$WORLD_ID" --season "$TARGET_SEASON_ID" --owner "$OWNER_ID" --incident "$INCIDENT_ID" --since "$OUTAGE_START_UNIX"
python -m app.choice_outage_admin restore --world "$WORLD_ID" --season "$TARGET_SEASON_ID" --owner "$OWNER_ID" --incident "$INCIDENT_ID"
```

첫 명령은 유효한 선택 기간 중 발생한 장애 시작 시각을 유닉스 초 단위로 등록한다. 장애가 열린 동안 해당 계정의 승계 확정과 다음 시즌 자동 전환을 보류한다. 실제 복구를 확인한 뒤 두 번째 명령을 실행한다. 복구 시각은 DB에서 읽는다. 응답을 받지 못하면 동일한 인자로 재시도하고 반환된 `started_at`과 `restored_at`을 확인한다. 같은 사건의 재시도로 기한이 다시 늘어나지 않는다.

복구 후 선택 기한은 기존 기한과 복구 후 7일 중 늦은 시각이다. 다음 시즌으로 넘어가면 미입장 캐릭터에 한해 남은 기간만 부여한다. 단순 미접속, 이미 확정한 선택, 삭제한 캐릭터는 이 명령의 보정 대상에서 제외한다.

### 월드 연구 수첩

`GET /v1/game/state`의 `me.worldGuild.research`는 종별 필수 증거와 확인한 항목을 구분한다. 정밀 추적 또는 정찰 성공으로 관찰하고 직접 참여한 전투에서 교전·처치·표본을 기록한다. 표본 기록은 재료를 소모하지 않는다.

연구 완료 후 해당 도시 시민권이 있는 캐릭터로 길드 입구에서 `POST /v1/world/research-reports`를 호출한다. 예를 들어 `facilityId="iseulon-guild"`, `speciesId="slime"`과 새 UUID인 `requestId`, 현재 플레이어 버전인 `expectedVersion`을 보낸다. 최초 보고 1점은 보고한 시즌에만 반영한다. 다음 시즌에도 보고 여부는 유지된다.

### 월드 필드 변이

새 월드 일반 개체에 한해 생성 시 변이를 한 번 추첨한다. 필드와 전투 유닛의 선택 필드 `worldMutation`에는 경화 `harden`, 탄성 `elastic`, 흡수 `absorb` 중 하나가 들어간다. 예를 들어 경화 개체가 직접 피해 10을 처음 받으면 7을 적용하고 전투 유닛에 `hardeningSpent=true`를 기록한다. 기존 개체는 재출현 전까지 유지한다.

채널 내부의 `mutationMetricsV1`에서 출현율은 `mutated / generated`, 발동률은 `activations / battles`로 구한다. 누락된 카운터는 0이며 분모가 0이면 비율은 미집계다. 변이 전투 수는 정산 시 한 번만 증가한다.

### 월드 전투 태세

월드 전투에서 `tactics.stanceOptions`에 표시된 선택지를 첫 행동으로 사용할 수 있다. 예를 들어 `POST /v1/game/battle/commands` 요청의 `action`에 현재 `battleId`와 `turnId`, `type="STANCE"`, `actionId="offense"`, `endTurn=false`를 보낸다. 전환은 1 AP를 소모하고 턴을 유지한다. `neutral` 복귀와 `defense` 전환도 동일한 조건을 따른다. 공격·수비 태세는 기본 공격과 보존 타격에 적용하고 공격 스킬에는 적용하지 않는다.

### 월드 장비의 공격 비용 미리보기

`GET /v1/game/equipment`의 현재·교체·해제 AP 요약은 월드 전용 캐릭터에게만 `worldAttackBudget`을 추가한다. 예를 들어 기본 4.50 AP, 장착 14,999 g인 경우 `baseHundredths=450`, `effectiveHundredths=350`이다. 보존 타격의 `preserve.reduceWeightG`는 5,000이다. 기본 최대 AP 자체가 낮으면 `missingBaseHundredths`에 부족분을 표시하며 중량 상한과 감량 필드는 생략한다. 기존 정수 AP 필드와 스토리 응답은 유지한다.

### 장비 사용 기록 복구

마이그레이션 016 적용 후 관리용 DB 연결에서 실행한다. 대상은 정산이 끝나고 장비 사용 근거 확인 때문에 승계가 보류된 캐릭터다. `--season`에는 장비를 사용한 **원천 시즌 ID**를 넣는다. 먼저 검증 명령으로 후보 수를 확인한 뒤 복구할 때만 `--apply`를 추가한다.

```bash
python -m app.equipment_review_admin --world "$WORLD_ID" --season "$SOURCE_SEASON_ID" --owner "$OWNER_ID"
python -m app.equipment_review_admin --world "$WORLD_ID" --season "$SOURCE_SEASON_ID" --owner "$OWNER_ID" --apply
```

검증 결과에서 `resolvedAt`이 비어 있으면 아직 적용되지 않은 상태다. 같은 계정과 원천 시즌을 재처리하면 최초 복구 시각과 후보 수를 반환한다. 완료 전투의 채널·직접 행동·보상·개체와 마감 기록을 대조한다. 근거가 없거나 서로 다르면 보류를 유지한다. 수동으로 후보를 추가하거나 원본 마감 기록을 수정하지 않는다.

복구 후 클라이언트에서 승계 미리보기를 다시 열면 복구 시각과 선택 기한을 확인할 수 있다. 별도 운영 장애가 진행 중이면 해당 장애의 복구 처리도 필요하다. 최종 장비 선택은 사용자가 직접 확정한다.

## 배포 모드와 선택 기능

| API 환경 | 추가 HTTP 보호 기본값 |
|---|---|
| APP_ENV 미지정, local, dev | off |
| service, prod | on |

`SLIME_SECURITY_MODE=on` 또는 `off`를 명시하면 기본값을 재정의한다. 추가 보호를 켜면 해당 모듈이 설치된 배포 이미지가 필요하다. 모듈이 없거나 옵션을 잘못 입력하면 기동을 중단한다. 기본 인증, 세션 만료, 소유권과 게임 권한 검사는 항상 적용한다. 추가 HTTP 보호는 API에만 적용한다.

공개 이미지와 기본 Compose 설정은 외부 후원 서비스를 요구하지 않는다. PostgreSQL 게임 API에서 로그인 후 `GET /v1/sponsorship/status`를 호출하면 활성화 여부만 반환한다. 배포 시 연동 모듈과 서비스 주소를 함께 제공한 경우에만 준비 상태를 확인한다. 연동이 없거나 검사에 실패하면 `enabled`가 false이며 게임 플레이는 계속된다. 서비스 비밀 파일과 배포 전용 코드는 공개 이미지에 넣지 않는다.

## 웹 클라이언트와 저장 확인

`slime-frontend` README에 따라 Node.js 22, npm, Python 3과 PyYAML을 준비한다. 프론트엔드 루트에서 `npm ci`와 `npm run dev -- --mode community`를 실행한다. 기본 개발 프록시는 API 포트 18080을 사용한다.

1. [웹 클라이언트](http://127.0.0.1:8080)에서 `visitor`로 로그인한다.
2. 기본 샘플의 새 캐릭터로 시작점에서 동쪽으로 한 칸 이동해 **공격**을 선택한다.
3. **탐사하기**를 누르고 worker가 보상을 정산할 때까지 기다린다. 기본 설정에서 잔액이 17코인 증가한다.
4. 월드를 나갔다가 같은 계정으로 접속해 좌표, 몬스터의 남은 체력과 잔액이 유지되는지 확인한다.

### API와 같은 주소에서 제공하기

API와 같은 주소에서 정적 클라이언트를 제공하려면 프론트엔드에서 `npx vite build --mode community --outDir dist-community`로 빌드하고 API 시작 전에 `SLIME_CLIENT_DIST`를 해당 출력 디렉터리의 절대 경로로 지정한다. 이 경우 브라우저에서 API 주소를 직접 연다.

Docker로 실행할 때도 먼저 위 클라이언트 빌드를 완료한다. 서버 루트에서 다음 명령으로 출력 폴더를 읽기 전용으로 연결한다.

```bash
export SLIME_CLIENT_DIST="$(cd ../slime-frontend/dist-community && pwd)"
docker compose -f compose.yaml -f compose.client.yaml up --build -d
```

## API로 확인하기

`POST /v1/auth/community/login`에 `login_name`과 `password`를 JSON으로 보내면 한 시간 동안 유효한 접속 토큰을 받는다. `POST /v1/auth/session`은 Bearer 토큰을 확인해 플레이어 ID와 세션 세대를 반환한다.

접속 토큰으로 `GET /v1/community/world`를 호출하면 시작 채널과 보유 코인, 현재 상태의 `revision`을 확인할 수 있다. `POST /v1/community/explorations`에 새 UUID인 `requestId`와 현재 `revision`을 보내면 탐사를 접수한다. worker가 정산하면 보유 코인과 상태 버전이 갱신된다. 연결이 끊겼을 때는 같은 요청 ID로 재시도한다.

`POST /v1/community/move`에는 목적지 `column`, `row`와 현재 `revision`을, `POST /v1/community/attack`에는 현재 `revision`을 보낸다. 각 행동 후 응답에서 새 버전을 확인한다.

## 샘플 설정

`config/community-world.yaml`의 `spawnChannel`은 시작 채널, `fixedReward`는 고정 보상량이다. 보상량은 0 이상의 정수이다. 변경 후 저장소 루트에서 다음 명령으로 설정을 확인한다.

```bash
python3 -c 'from app.world_table import load_community_world_table; print(load_community_world_table("config/community-world.yaml"))'
```

필드에서 동서남북으로 한 칸씩 이동할 수 있다. 서버가 맵 경계와 통행 제한 셀을 검사하고 현재 위치를 저장한다. 운영자는 `config/community-map.yaml`에서 크기·시작점·통행 제한 셀을 설정한다. 기존 플레이어가 저장한 좌표는 맵 편집 시에도 유지되므로 사용 중인 필드를 축소할 때는 좌표 이관을 함께 준비한다.

샘플 필드의 조우 좌표로 이동하면 **공격**을 선택할 수 있다. 공격 결과와 몬스터의 남은 체력은 플레이어별로 저장된다. 운영자는 `config/community-encounter.yaml`에서 조우 위치와 전투 수치를 설정한다.

Docker에서는 설정을 편집한 뒤 `docker compose restart api`로 다시 읽는다.

현재 채널 주소를 정규화하는 공통 모듈을 포함한다. Python에서 `app.channel_addresses.normalize_channel_address("AA022")`를 호출하면 `aa22`를 반환한다.

## 서버 코드 이용 조건

이 저장소의 코드를 이용해 비영리 커뮤니티 서버를 운영하고, 그 운영에 필요한 코드를 수정할 수 있다. 비영리 운영자는 별도 허가 없이 후원을 받을 수 있다. 수정판을 배포하거나 다른 이용자에게 서비스할 때의 소스 게시 의무는 [SLIME 비영리 소프트웨어 라이선스](LICENSE)를 따른다.

공통 실행 코드와 공개 게임 데이터는 이 저장소에서 함께 관리한다.

## 모델과 생성 에셋의 이용 조건

위 비영리 운영 허용은 이 프로젝트의 서버 코드에 관한 안내이다. SLIME 제작 도구에서 사용하는 AI 모델에는 각 배포자의 이용 조건이 적용된다. 모델을 내려받거나 실행·수정·재배포하는 사용자는 자신이 사용하는 기본 모델·체크포인트·LoRA별로 정확한 버전의 라이선스 원문을 직접 확인하고 준수해야 한다. 외부 생성 API를 사용했다면 생성 당시의 서비스 약관도 확인한다.

게임에 생성 이미지·음원 등을 포함할 때는 해당 에셋의 출처와 이용 조건을 확인한다. 모델 가중치의 재배포 허용 여부, 생성물의 게임 내 사용·재배포 허용 여부, 출처 표시와 동봉할 고지는 각각 확인할 항목이다. 확인한 조건은 해당 모델 또는 에셋의 배포 안내에 기록한다.

### PostgreSQL 기존 계정과 저장 슬롯

기존 DB의 **격리 복제본**에서 스키마 이관을 완료하고 이전 서버와 worker의 쓰기가 중지된 상태에서 사용한다. 기존 설치에도 관리자가 `python -m app.game_roles --api sample_api --worker sample_worker`를 다시 실행해 API에 캐릭터와 저장 슬롯 권한을 부여한다.

기존 외부 계정에 자체 운영 로그인 수단을 추가하려면 관리자가 사용자 본인과 계정 소유권을 별도로 확인한 뒤 DB 관리 권한으로 다음 명령을 실행한다. 이 작업으로 외부 인증 없이 로그인할 수 있게 되므로 외부 인증이 강제되는 환경에서는 사용하지 않는다.

```sh
python -m app.postgres_accounts --create visitor --existing "$ISSUER" "$SUBJECT_UUID" "$OWNER_ID"
```

세 값이 같은 계정에 속해야 한다. 비밀번호는 대화형으로 입력한다. 기존 로그인 이름이나 이미 연결된 계정은 덮어쓰지 않는다. 기존 외부 토큰은 자체 운영 세션으로 승계하지 않는다.

- `POST /v1/auth/community/login`과 `POST /v1/auth/session`은 계정 ID를 반환한다. 게임 API의 `GET /v1/auth/me`는 선택된 플레이어 ID와 자체 운영 세션 세대를 반환한다.
- 게임 채널을 초기화한 뒤 새 계정으로 `POST /v2/players/me`에 `nickname`, UUID `requestId`, `expectedVersion: 0`을 전송한다. 시작 장비와 시민권 등은 `deploy/initial-player.json`을 따른다. 커뮤니티 샘플에 사용한 계정과 분리한다.
- 전용 필드 캐릭터는 생성할 때 `fieldStoryEquipment`에서 해당 편의 장비만 받는다. 페인은 훈련용 장창을 주무기에, 훈련용 갑옷을 몸통에 장착하고 시작한다. 기존 캐릭터를 다시 선택해도 지급하거나 장착 상태를 바꾸지 않는다. `starterEquipment`에 정의한 장비는 제작 목록에 추가되지 않는다.
- 오픈월드의 기본 배포 설정은 `PREPARING`이다. 격리된 시즌 검사에서는 `deploy/world-series.json`의 설정을 테스트 프로세스에서만 대체한다. `worldId`, `worldSeasonId`, `worldSeasonStartsAt`(한국 시간 월요일 0시의 정수 Unix 초), `worldSeasonPolicyVersion`(양의 정수)을 설정한다. 전용 캐릭터 생성 시 일정을 고정하고 `me.worldSeason`으로 시작·종료 시각과 정책 버전을 제공한다. 시즌은 시작 시각부터 112일이며 종료 시각은 포함하지 않는다.
- `POST /v1/world/enter`에 새 요청 UUID와 생성 결과의 버전을 보낸다. 최초 생성 또는 월드 입장 시 한국 날짜 기준 계정당 하루 한 번 400 FP를 지급한다. 모든 스토리와 오픈월드가 잔액과 회복 시각을 공유한다. 접속 여부와 관계없이 3분마다 1 FP씩 최대 1,000 FP까지 회복한다. `GET /v1/game/state`로 현재 상태를 확인한다. 채널별 기본 정원은 100명이며 `SLIME_CHANNEL_CAPACITY`로 설정한다. `SLIME_RESPAWN_MULTIPLIER`의 기본값은 1이다. 2 이상의 정수를 지정하면 접속 인원에 따라 리젠 속도가 정원에서 해당 배율까지 선형으로 증가한다. 자리를 예약한 미접속 전투 참가자는 속도 계산에서 제외한다.
- `POST /v2/players/me/attributes`의 `attribute`로 능력치에 CP를 배분하고 `POST /v2/players/me/skills`의 `skill`로 보유 스킬에 SP를 사용한다. 양쪽 모두 새 `requestId`와 최신 `expectedVersion`이 필요하다.
- `GET /v2/players/me`는 기존 플레이어의 ID와 닉네임만 반환한다. 월드 상태는 `GET /v1/game/state`에서 조회한다.
- `GET /v2/players/me/story-characters`에서 기존 캐릭터를 조회한다. 같은 경로에 `fromPlayerId`, `generation`, `seasonId`, `mode="SEASON"`을 POST하면 활동 중이 아닌 기존 시즌 캐릭터 간 선택을 변경한다. 변경 후 목록과 슬롯을 다시 조회한다. 오픈월드가 개방됐고 자격을 충족하면 `mode="WORLD_STORY"`로 전용 캐릭터를 선택한다. 전용 캐릭터를 처음 만들 때는 `nickname`도 보낸다.
- `GET /v2/players/me/save-slots` 또는 `GET /v1/game/save-slots`에서 현재 시즌의 저장본과 복구 신청을 조회한다. 수동 저장은 같은 경로 아래 `PUT /manual1` 또는 `PUT /manual2`로 요청한다. 본문의 `expectedRevision`은 빈 슬롯이면 null, 갱신이면 조회한 UUID다. 이전 시즌 슬롯은 보존한다.
- `POST /{slot_name}/restore-requests`에 조회한 `expectedRevision`을 보내면 해당 시점의 저장본을 검토용으로 고정한다. auto 슬롯도 신청할 수 있다. 신청으로 현재 플레이어와 자산을 변경하지 않는다. 자동 저장 생성과 승인 후 실제 복구는 별도 기능이다.

기존 플레이어를 커뮤니티 샘플 월드 형식으로 변환하지 않는다. SQLite 샘플은 위 절차가 필요 없다.

### 오픈월드 경로의 출발 위치 확인

오픈월드 캐릭터로 로그인한 뒤 `GET /v1/maps/route?destination=<목적지 지도 ID>`를 호출한다. 서버는 조회 시점의 출발 지도와 칸을 기준으로 `originProtected`를 판정한다. 마을에서는 참이며, 야외에서는 도로와 상하좌우 인접 칸에 도로 보호가 적용된다.

다음은 출발 칸이 도로 보호 밖이고 목적지까지 이어지는 경로가 없는 응답 예시다.

```json
{
  "origin": "origin",
  "position": {"column": 1, "row": 1},
  "destination": "destination",
  "options": [],
  "originProtected": false
}
```

결계탑의 안전 범위는 별도로 적용되므로 `false`만으로 선공 가능 여부를 단정할 수 없다. 출발 칸이 보호돼도 경로 중간에는 보호 밖인 칸이 있을 수 있다. 구버전 서버가 이 필드를 생략하면 출발 칸의 보호 안내를 숨긴다. 플레이어가 이동하면 새 위치에서 다시 조회한다.

오픈월드 상태 응답의 `map.connections[]`에는 출구별로 `roadProtection`이 포함될 수 있다. `here`는 현재 지도의 출구 칸, `arrival`은 맞은편 지도의 도착 칸을 뜻한다. 플레이어가 출구에 도착하기 전에는 `here`가 현재 위치의 보호 여부와 다를 수 있다. 두 지도의 연결이나 도로 정보를 확인할 수 없으면 해당 출구의 보호 안내를 생략한다. 필드가 없을 때는 보호 여부를 알 수 없다.

예를 들어 아래 출구로 이동하면 보호 밖에 도착한다. 이 정보는 전환 가능 여부나 이후 경로 전체의 보호를 보장하지 않는다.

```json
{
  "id": "east",
  "column": 2,
  "row": 1,
  "direction": "east",
  "target": "plain",
  "targetWaypointId": "west",
  "roadProtection": {"here": true, "arrival": false}
}
```

### 게임 원장으로 PostgreSQL 기본 채널 초기화

SQLite와 PostgreSQL 커뮤니티 샘플에는 이 단계가 필요 없다. 기존 게임 월드를 준비할 때는 서버와 같은 버전의 `map-data.lock.yaml`에 일치하는 `slime-assets/assets/maps` 디렉터리를 준비한다. Docker에서는 초기화 컨테이너에 읽기 전용으로 마운트하고 `SLIME_MAP_ASSET_ROOT`에 컨테이너 내부 경로를 지정한다.

저장소 루트에서 아래 명령으로 DB 접속 없이 잠금 목록, 원장, 필드 배치와 도시 목록을 검증한다.

```sh
export SLIME_MAP_ASSET_ROOT="$PWD/../slime-assets/assets/maps"
python -m app.postgres_game_world
```

DB 스키마 적용 후 기존 서버의 쓰기가 중지된 격리 복제본이나 새 DB에서 관리 역할로 실행한다. 기존 설치에도 API 역할의 채널 주소 조회 권한을 추가한다. 역할명은 설치 환경에 맞게 지정한다.

```sh
python -m app.game_roles --api sample_api --worker sample_worker
python -m app.postgres_game_world --initialize
```

기본 채널 ID는 맵 ID와 같다. 신규 필드에는 고정·무작위 몬스터를 배치하고 도시는 비워 둔다. 기존 채널의 진행 상태, 몬스터 인스턴스와 주소를 보존한다. 주소가 없으면 사용하지 않는 a열 주소를 배정한다. 기존 맵 연결이 충돌하면 이번 초기화 트랜잭션을 취소한다. 원장 변경을 기존 월드에 재적용하는 명령이 아니다.

게임 API에서 자체 운영 토큰을 사용해 `GET /v1/game/state`를 호출하면 선택된 기존 캐릭터의 기본 상태와 현재 채널 주소, 필드에서 보이는 몬스터 요약을 조회할 수 있다. 맵을 연결한 경우 현재 맵과 서버 시각을 상태에 포함한다. 샘플 계정은 기존 `/v1/community/world`를 사용한다.

### 로컬 개발용 PostgreSQL 게임 실행

Linux에서 Docker Compose, Python venv, OpenSSL, sha256sum과 인접한 `slime-assets`가 필요하다. 저장소 루트에서 다음 명령을 사용한다. 이 구성은 `slime-game-dev` 프로젝트의 영구 볼륨과 호스트의 `127.0.0.1:15433`을 사용한다. 기존 DB를 변경하거나 가져오지 않는다.

```bash
bash scripts/dev_game.sh db
bash scripts/dev_game.sh setup
bash scripts/dev_game.sh account visitor
```

계정 생성은 최초 한 번만 실행한다. Setup은 API와 worker가 정지한 상태에서 실행한다. 관리자 및 역할별 비밀번호 파일은 Git에서 제외되는 `.local/dev-game/`에 보관한다. 볼륨과 비밀번호 파일을 함께 보존한다. 별도 터미널에서 각각 `bash scripts/dev_game.sh worker`와 `bash scripts/dev_game.sh api`를 실행한다. `http://127.0.0.1:18080/readyz`에서 준비 상태를 확인한다. worker와 API를 종료한 뒤 `docker compose -p slime-game-dev -f compose.dev-db.yaml stop game-db`로 데이터베이스만 정지한다. 다시 시작할 때는 `bash scripts/dev_game.sh db`를 사용한다.

### PostgreSQL 게임 월드 실행과 재시작 검사

공개 샘플과 게임 월드는 같은 서버 이미지에서 서로 다른 경로를 사용한다. 게임 월드에 들어갈 계정은 샘플 채널에 먼저 입장시키지 않는다. 새 DB라면 위의 DB 접속 설정과 LOGIN 역할을 준비한 후 관리 역할로 다음을 실행한다. 기존 DB라면 백업을 복원한 격리 복제본에서 먼저 검증한다.

```bash
export SLIME_STORY_ASSET_ROOT="$PWD/../slime-assets"
export SLIME_MAP_ASSET_ROOT="$SLIME_STORY_ASSET_ROOT/assets/maps"
python -m app.content_release
python -m app.game_ledger
python -m app.db
python -m app.game_roles --api sample_api --worker sample_worker
python -m app.postgres_game_world --initialize
python -m app.postgres_accounts --create adventurer
```

위의 게임 API·worker 환경 변수와 비밀번호 파일을 설정한다. 브라우저 클라이언트가 사용할 실제 출처를 `SLIME_REALTIME_ORIGINS`에 지정한다. 맵은 API와 worker에, 가람편 삽화는 API에 읽기 전용으로 연결한다.

```bash
docker compose -f compose.postgres.yaml -f compose.fields.yaml -f compose.story.yaml up -d --build --wait
```

1. `GET /healthz`로 API 응답을, `GET /readyz`로 worker의 콘텐츠 일치 여부와 최근 상태 보고를 확인한다.
2. `POST /v1/auth/community/login`에 `login_name`과 `password`를 보내고 이후 요청에 `Authorization: Bearer <access_token>`을 사용한다.
3. 최초 한 번 `POST /v2/players/me`에 UUID 형식의 `requestId`, `expectedVersion=0`, `nickname`을 보낸다. 시작 위치·시민권·장비·기본 의상은 `deploy/initial-player.json`에서 읽는다.
4. `POST /v1/world/enter`에 새 `requestId`와 생성 응답의 `version`을 `expectedVersion`으로 보낸다. 이후 플레이어 명령은 최신 `state.me.version`을 기준으로 보낸다. 응답이 유실된 같은 명령의 재시도에는 원래 ID와 본문을 사용한다.
5. 재접속 후 `GET /v1/game/state`로 캐릭터 위치, 버전, 가방, 전투 결과를 확인한다. `GET /v2/maps/world`는 전체 맵 목록을 제공한다.

오픈월드 단독 사냥에서 승리하면 `lastResult.dissection`에 재료 품질 판정에 실제로 적용된 해부 담당자와 숙련도가 표시될 수 있다. 예를 들어 `{"operatorId":"player-1","usableLevel":1}`은 본인의 해부 1레벨이 적용됐다는 뜻이다. 재료를 얻지 못해도 표시될 수 있다. 이전 기록이나 파티·대여 동료 전투 등에서 이 필드가 없으면 적용 여부를 추정하지 않는다.

단독 승리 시 `lastResult.materials[]`의 선택 필드 `preservationCounts`는 실제 지급된 원물의 품질별 수량이다. 예를 들어 `{"materialId":"fur","quantity":2,"preservationCounts":{"normal":1,"intact":1}}`은 보통 1개와 온전 1개다. 손상은 `damaged`로 표시한다. 합계가 지급량과 다르거나 이전 기록에 정보가 없으면 등급을 추정하지 않는다.

독립 검사에서는 임시 DB와 임의 포트를 사용한다. 저장소 루트에서 다음 명령을 실행하면 역할 생성부터 신규 계정의 입장, 이동, 공방 수령, 맵 전환, 전투, 재시작과 worker 중단 감지까지 확인하고 검사 프로젝트를 제거한다.

```bash
docker build --target postgres-game -t slime-postgres-game:local .
bash scripts/test_game_restart.sh
```

worker는 만료된 소포·보상·대화와 접속 티켓을 정리하고 파티의 준비 기한을 검사한다. 실시간 이벤트는 10분이 지난 연속 구간부터 정리한다. 재연결에 필요한 기록이 없으면 최신 상태를 다시 전송한다. 기존 설치에서는 API와 worker를 갱신하기 전에 `python -m app.game_roles --api sample_api --worker sample_worker`를 다시 실행한다.

### 도시와 의뢰

- 도시 시설은 해당 입구에서 이용한다. 길드 매입가와 시민권 비용은 견적을 받은 뒤 결제한다. 서점의 스킬 카드는 구매 후 사용해야 기술을 배운다.
- `GET /v1/game/npcs/{npcId}/main-events`로 의뢰를 확인하고 `POST /v1/game/main-events/{eventId}/accept`와 `/complete`에 방문한 `npcId`와 `expectedVersion`을 보낸다. `GET /v1/game/main-events?includeCapacity=true`에서 수락 건수와 상한을 확인한다.
- `GET /v1/game/refining-missions`에서 정제 임무를 확인한다. 진행 중인 임무 취소는 일반 제작 계약과 구분한다. 기간 의뢰와 전용 의상은 오픈월드 개방 조건을 적용한다.
- 필드 휴식과 안전 도시의 자동 회복은 접속 및 활동 기한까지만 정산한다. 응급처치, 정찰과 자원 탐색은 도시와 안전지대 밖에서 사용한다.

### 기존 필드의 이동과 실시간 연결

기존 서버와 동시에 같은 DB에 쓰지 않는다. 먼저 기본 채널 초기화를 마치고 기존 설치에도 `python -m app.game_roles --api sample_api --worker sample_worker`를 다시 적용한다. 기본 Compose 설정에는 필드 이동과 배회가 꺼져 있다. DB와 역할 환경 변수를 준비한 뒤 아래와 같이 두 프로세스에 같은 맵 디렉터리를 읽기 전용으로 연결한다.

```sh
export SLIME_MAP_ASSET_ROOT="$(cd ../slime-assets/assets/maps && pwd)"
export SLIME_REALTIME_ORIGINS=http://localhost:5173
docker compose -f compose.postgres.yaml -f compose.fields.yaml up --build -d
```

브라우저 접속을 허용할 실제 Origin을 쉼표로 구분해 지정한다. 기본값은 Origin 헤더가 없는 클라이언트만 허용한다. 맵을 명시한 경우 잠금 검증 실패 시 기동을 중단한다. API와 worker의 필드 활성화 여부가 다르면 준비 상태 검사에 실패한다.

- 기존 서버 세션이 종료된 `FIELD` 캐릭터로 `GET /v1/game/state`를 조회한다. `POST /v1/game/moves` 본문에는 새 UUID인 `requestId`, `me.version` 값인 `expectedVersion`, 목적지 `position` 객체의 정수 `column`과 `row`를 넣는다. 재시도할 때 같은 본문을 보낸다. 성공 응답에는 새 플레이어 버전과 이벤트 순번이 들어 있다.
- 한 번에 상하좌우 한 칸을 이동한다. 최소 간격은 0.25초다. 지형, 높이, 교량, 통행 차단과 FP 비용을 검사한다. 도시에서는 이동 FP를 차감하지 않는다. worker는 이전 세션이 비활성인 필드 캐릭터가 저장된 채널을 약 2초마다 확인해 배회 몬스터를 이동시킨다. 접속자가 없어도 해당 채널은 처리된다.
- 인증 후 `POST /v1/realtime/tickets`로 30초짜리 일회용 티켓을 받는다. 새 티켓을 발급하면 같은 플레이어의 이전 미사용 티켓은 만료된다. WebSocket `/v1/realtime` 연결 후 5초 안에 첫 JSON 메시지로 `{"protocolVersion":2,"ticket":"발급값"}`을 보낸다. URL에 티켓을 넣지 않는다.
- 재접속 시 첫 메시지에 직전 상태의 `generation`, `epoch`, `cursor`를 묶어 `resume`으로 추가할 수 있다. 검증된 이동 이벤트가 1~32건이면 `resumed` 다음에 `state`를 보낸다. 순번 누락, 세대 변경, 채널 갱신 등으로 복원할 수 없으면 최신 `snapshot`을 보낸다. 세션 종료 시 연결을 닫는다. ACK 저장은 지원하지 않는다.

### 필드 1인 전투

위 필드 설정을 사용한다. 기존 설치에는 관리자가 `python -m app.game_roles --api sample_api --worker sample_worker`를 다시 적용한다. API에 채널 상태 갱신과 보상·사냥 원장 추가 권한이 필요하다. 기존 서버와 동시에 같은 DB를 사용하지 않는다.

`POST /v2/players/me/skill-loadout`에 기존 요청 ID와 버전, `skills`와 함께 순서가 있는 `actionIds`를 보낸다. 예를 들어 롱소드 베기만 장착하려면 `{"skills":["longsword_technique"],"actionIds":["longsword_cut"]}`를 요청에 포함한다. 두 목록을 모두 비우면 전체 해제한다. `skills`는 액션에 해당하는 스킬을 처음 등장하는 순서대로 중복 없이 나열한다. 캐릭터 조회의 `availableBattleActionIds`와 `battleSkillSlotLimit`을 따른다. 기본 공격과 신체활동 방어는 슬롯을 쓰지 않는다.

`battleActionLoadout`이 없는 저장본은 기존 스킬 단위로 동작한다. 액션 목록을 저장한 뒤에는 액션 단위 요청만 허용한다. 기존 전투의 시작 시점 정보는 유지된다. 기존 `POST /v1/game/battle/loadout`에서는 `skills` 대신 `skillIds`를 사용한다. 요청마다 새 `requestId`와 현재 `expectedVersion`(`me.version`)을 전달한다.

전투가 활성화되어 진행자의 첫 턴이 열릴 때와 이후 진행자의 자기 턴이 시작될 때마다 계정 공통 FP를 1씩 차감한다. 스토리·선공·자동 전투에도 적용한다. 실시간 파티는 준비가 끝나면 파티장만 부담한다. 파티원·대여원·적의 턴, 같은 턴의 추가 행동과 재전송에는 FP를 더 쓰지 않는다. 전투 중 음수가 되어도 계속 진행할 수 있다. 필드 복귀 후에는 0 이상으로 회복해야 수동 조우가 가능하며 이동에는 해당 비용이 필요하다.

API와 자동 전투 worker에 같은 버전을 적용한다. 서버는 전투 데이터에 진행자 캐릭터 ID(`fpPayerId`)와 마지막으로 정산한 턴 번호(`fpChargedTurnId`)를 저장한다. 기존 전투를 이어갈 때는 다음 진행자 턴부터 적용한다. 전투 중 `me.fp`는 조회한 계정의 잔액이다.

1. `GET /v1/game/state`에서 현재 플레이어 버전과 몬스터 ID를 확인한다. 안전구간 밖의 1인 캐릭터로 인접한 몬스터를 선택하고 `POST /v1/game/encounters/reserve`에 `requestId`(새 UUID), `expectedVersion`(`me.version`), `monsterId`를 보낸다. 이동 직후 공격적인 몬스터의 감지 범위에 들어오면 가장 가까운 대상부터 자동으로 조우한다.
2. 1인 조우는 즉시 전투로 진입한다. 상태의 `battle`에 전투 맵, 유닛과 현재 턴이 들어 있다. `POST /v1/game/battle/commands`에는 새 `requestId`, `expectedVersion`(`battle.version`), `action`을 보낸다. 행동마다 `action.battleId`에 `battle.id`, `action.turnId`에 `battle.turnId`를 넣는다.
   재접속 시에도 같은 `battle`을 읽는다. `field`는 화면용 지형이고 기존 `battlefield`는 유지한다. `order[index]`가 현재 유닛이며 `tactics`는 본인 턴의 이동 경로, 공격과 스킬 대상을 담는다. `log`에는 저장된 최근 행동 최대 50건이 들어간다. 과거 기록에는 시각과 피해량이 없을 수 있다. 스토리 전투는 `storySceneId`로 구분한다.
3. `action.type`은 목적지 이동 `MOVE`(`position`), 인접 적 기본 공격 `ATTACK`(`targetId`), 방어 `GUARD`, 턴 종료 `END_TURN`, 항복 `SURRENDER`를 지원한다. 이동 비용은 도착 칸의 지형에 따라 결정한다. 기본 공격과 방어는 전투 생성 시 `ledger/items/equipment/action-points.yaml`의 `basicAttackApCost`와 `guardApCost`를 저장한다. 현재 각각 3 AP와 1 AP이며 진행 중인 전투에는 저장된 비용을 적용한다. 스킬은 `type`을 `SKILL`로 지정하고 `battle.battleSkillActions`의 키를 `actionId`에, 대상 유닛 ID를 `targetId`에 넣는다. 예를 들어 `fire_bolt`는 4 AP를 쓴다. 장비와 사거리는 시전 시 다시 검사한다.
   기본적으로 한 행동 뒤 동료와 적이 행동한다. 이동·공격·스킬에 `action.endTurn=false`를 지정하면 AP가 남고 적이 살아 있는 동안 같은 턴에 행동을 이어간다. 이때도 매번 새 `battle.version`을 사용한다. 다음 턴 예상 잔액은 전투에 저장한 회복률과 이월 여부를 적용한 `nextTurnAp`에서 확인한다. 같은 명령을 재시도할 때는 요청 ID와 본문을 유지한다.
4. 종료 후 `lastResult`에서 결과와 획득량을 조회한다. 처치한 개체별로 사냥 기록과 전리품을 정산한다. 항복 시 획득 재료 손실과 체력 감소 가능성이 있다. 패배 시 안전구간으로 귀환하고 worker가 분 단위로 HP를 회복한다. 최대 HP의 절반 이상 회복하면 이동과 조우가 가능하다.
5. worker가 원장 대기 시간이 지난 개체를 새 인스턴스 ID로 재배치한다. 이 경로는 새 1인 전투에서 발생한 리스폰만 처리한다. 재접속 시 진행 중인 1인 전투를 이어갈 수 있다. 접속 종료만으로 자동 항복하지 않는다.

#### 기존 온라인 파티의 필드 전투

관리자는 실제 역할 이름을 사용해 `python -m app.game_roles --api sample_api --worker sample_worker`를 다시 적용한다. API가 참가자의 실시간 접속 여부를 확인할 수 있어야 한다. API와 worker는 함께 갱신한다.

1. 같은 채널의 기존 파티원이 모두 실시간 연결을 유지하고 안전구간 밖에서 몬스터 3칸 이내에 모인다. 대여 편성과 함께 사용할 수 없다. 파티장이 인접한 몬스터에 `POST /v1/game/encounters/reserve`를 요청한다.
2. 2명 이상이면 `GET /v1/game/state`의 `reservation`에 예약이 표시된다. 파티장은 자동 동의한다. 나머지 참가자는 15초 안에 `POST /v1/game/encounters/ready`에 새 `requestId`, `expectedVersion`(`me.version`), `reservationId`를 보낸다. 취소는 같은 본문 형식으로 `POST /v1/game/encounters/cancel`을 사용한다.
3. 전원 동의 시 `PREPARING` 전투에 들어간다. 파티장을 포함한 전원이 30초 안에 전투 명령 `READY`를 보낸다. 각 명령은 최신 `battle.version`과 `turnId`를 사용한다. 예약 또는 준비 시간이 지나면 worker가 보상 없이 필드로 돌려보낸다.
4. `ACTIVE` 상태에서 `currentActorId`의 캐릭터가 행동한다. 생존한 파티원들이 순서대로 턴을 마치면 몬스터가 행동한다. 파티 전투에서는 한 턴 자동 행동인 `AUTO_TURN`을 지원한다. `AUTO_PLAY`는 1인 전투에서만 사용한다. 항복은 모든 참가자의 동의가 필요하다. 전리품은 참가자 ID 순서로 순환 분배한다.

#### 전투 이동과 지형 비용

`GET /v1/game/equipment`의 목록과 장착 슬롯에는 제작 레벨과 성능 버전이 확인된 장비에만 `"itemLevel": 2, "performanceVersion": 1`처럼 두 필드가 함께 표시된다. 수령 시 장비에 저장하며, 이전 장비는 일치하는 수령 완료 계약에서 확인한다. 기록이 없는 시작 장비 등에는 레벨을 붙이지 않는다.

`python -m app.game_ledger`와 발행 검사는 행동력 원장의 공격·방어 비용과 AP당 무게가 양의 정수인지 확인한다. 장비 무게는 중복 장비를 한 번만 합산한 뒤 내림한다. `scope`와 `rounding`을 지정하면 각각 `equipped_unique_instances`와 `floor_total_weight`만 허용한다. 이월 여부에는 불리언을 사용한다.

행동력 원장의 `apPerAttributePoint`는 신체·영성 합계 1점당 AP 증가량이다. 소수점까지 합산해 계수를 곱한 뒤 내림하고 장비 감점을 뺀 뒤 `minimumEffectiveAp`를 하한으로 적용한다. 두 값은 0 이상의 정수이며 생략하면 각각 1과 0이다.

지형 비용이 있는 전투는 같은 원장의 `carryOverAp`와 `recoveryBasisPoints`를 생성 시 고정한다. 기본값은 이월 사용과 5000(50%)이다. 0~10000 사이의 정수로 회복률을 설정하며 최대 AP에 비율을 곱해 내림한 뒤 페널티를 뺀다. 회복량은 0 이상이며 이월을 끄면 잔액을 0으로 초기화한 뒤 회복한다.

새 필드·스토리 전투에서는 `ledger/movement/terrain-costs.yaml`의 AP 비용과 전장 지형을 시작 시점에 저장한다. 지형 비용이 없는 기존 전투는 인접 한 칸 이동과 턴마다 AP를 모두 회복하는 방식을 유지한다.

- `battle.movementOptions`에서 목적지별 `minimumApCost`, `expectedApCost`, `maximumApCost`를 확인한다. `MOVE`의 `position`에 목적지를 보내면 현재 AP만큼의 걸음 수 안에서 예상 비용이 가장 낮은 경로를 선택한다.
- 칸마다 진입 직전에 기본 비용을 확인하고 지형에 따라 추가 비용을 추첨한다. 기본 비용을 낼 수 없으면 멈춘다. 이월을 사용하는 전투에서 마지막 칸의 추가 비용으로 AP가 음수가 되면 다음 턴 회복량에서 상쇄된다. `battle.lastMovement`에 플레이어의 마지막 요청 위치, 중도 정지 여부와 칸별 차감 결과가 표시된다.
- 자동 접근은 플레이어와 대여 동료의 경우 최대 비용을, 몬스터는 예상 비용을 기준으로 경로를 고른다. 교량 상판에는 도로 비용을 적용하고 교량 옆에서 상판으로 진입할 수 없다.
- 대형·초대형 유닛은 시작 위치와 이동 가능 여부를 2×2칸으로 검사한다. 쓰러진 유닛은 이동을 막지 않는다.

#### 몬스터 자동 행동

새 필드 전투는 `ledger/monsters/skills.yaml`의 종별 스킬을 사용한다. 조우에 `skillVariantId`가 있으면 `ledger/monsters/skill-variants.yaml`의 능력치, 스킬과 무기를 적용한다. 전투가 시작된 뒤에는 저장한 구성을 유지한다. 기존 전투와 등록되지 않은 외부 샘플 종은 기존 단일 행동을 유지한다.

- 몬스터는 매 턴 AP를 회복하고 이동·공격·스킬을 반복한다. 이동에는 지형별 AP, 기본 공격에는 전투별 비용을 쓰며 스킬 비용은 행동 원장을 따른다. `battle.units`에서 `ap`, `maxAp`, 변형의 `monsterVariantId`를 확인할 수 있다.
- 체력이 절반 이하인 자신이나 동료를 회복할 수 있으면 실제 회복량이 큰 행동을 우선한다. 공격할 때는 사거리까지 예상 이동 비용이 가장 낮은 대상을 고른다. 최대 피해가 대상의 남은 체력 이하인 공격 중 가장 강한 것을 선택하고, 모두 초과하면 AP 비용을 최소화한다.
- 장검 변형은 무기가 파손되면 맨손 공격으로 전환한다. 장비 상태는 해당 전투에만 적용된다.
- API와 worker는 같은 버전으로 갱신한다. 이번 변경에 추가 DB 권한은 필요하지 않다.

#### 특수 스킬 판정

- 밀치기(`longsword_push_kick`)는 인접한 적을 공격 방향으로 밀어낸다. 같은 체급은 3칸이며 공격자가 한 체급 클 때마다 1칸 늘고 작을 때마다 1칸 줄어든다. 이동 중 경계, 통과할 수 없는 높이 차, 장애물이나 생존 유닛에 막히면 그 앞에서 멈춘다. 대형과 초대형은 2×2칸을 점유하는 것으로 검사한다. 밀려난 유닛의 이동 AP는 소모하지 않는다.
- 호위자가 대신 맞으면 호위자의 방어력을 해당 공격에 한해 두 배로 계산한다. 밀치기 방향은 원래 목표 기준이며 호위자의 위치에서 이동을 시작한다. 호위자와 보호 대상이 떨어지거나 한쪽이 쓰러지면 보호가 풀린다.
- 견제 베기(`longsword_harassing_cut`)로 피해를 받고 살아남은 AP 사용 유닛은 다음 턴에 AP를 2 적게 회복한다. 반복 적용해도 누적되지 않는다. AP가 없는 이전 전투의 몬스터에는 적용되지 않는다.
- 포식의 일격은 실제로 잃은 HP를 0.01 단위로 계산해 흡수량을 정한다. 큰 궤적 베기와 집중 화염은 지정한 한 대상만 공격한다.

#### 플레이어 자동전투

전투 전 `POST /v1/game/battle/automatic-pattern`에 새 `requestId`, `expectedVersion`(`me.version`), `pattern`을 보낸다. 저장 결과는 `me.automaticPattern`으로 확인한다. `pattern`에 `null`을 보내면 기본 행동으로 돌아간다.

다음은 불 마법을 장착한 캐릭터의 `pattern` 예시다.

```json
{
  "version": 1,
  "rules": [
    {"condition": "SELF_HP", "hpPercent": 40, "action": "SKILL", "actionId": "fire_bolt"},
    {"condition": "ALWAYS", "action": "ATTACK"},
    {"condition": "ALWAYS", "action": "APPROACH"},
    {"condition": "ALWAYS", "action": "END_TURN"}
  ]
}
```

규칙은 1~10개이며 마지막은 항상 `ALWAYS`와 `END_TURN`이다. `SELF_HP`는 자신, `ALLY_HP`는 자신을 포함한 생존 아군 중 하나의 체력이 `hpPercent`(1~100) 이하이면 성립한다. 스킬은 등록 시 레벨과 장착 여부를 확인한다. 행동마다 처음부터 조건을 평가하고 사용할 수 없는 행동은 건너뛴다.

전투 명령의 `action`에는 `type`을 `AUTO_TURN`으로 지정하고 `battleId`, `turnId`만 함께 보낸다. 수동 행동 후 남은 AP로도 실행할 수 있다. 패턴이 없으면 가까운 적에게 접근하고 기본 공격한다. 경로가 막히면 턴을 종료한다. 한 요청은 현재 턴까지만 처리하며 여러 행동을 해도 전투 버전은 한 번 증가한다. 다음 턴은 새 명령을 기다린다.

#### 지속 자동전투

기존 설치는 관리자가 실제 역할 이름으로 `python -m app.game_roles --api sample_api --worker sample_worker`를 다시 실행한다. 이 명령은 유효한 실시간 연결만 조회하는 `game.live_auto_connections` 뷰를 만들고 worker에 전투 정산과 이벤트 저장 권한을 부여한다. API와 worker는 함께 갱신한다.

1. `/v1/realtime` 연결에서 첫 상태를 수신한다. 전투 중 `POST /v1/game/battle/commands`에 현재 전투 버전과 새 요청 ID를 사용하고, `action`에 `type="AUTO_PLAY"`, `enabled=true`, `battleId`, `turnId`를 넣는다.
2. worker가 한 번에 한 행동씩 처리한다. 다음 행동은 이동 후 0.33초, 그 외에는 0.45초가 지난 뒤부터 처리할 수 있다. 실제 시각은 worker 실행 주기에 따라 달라진다. 매 행동마다 전투 버전과 이벤트 커서가 증가하며 다음 턴에도 자동으로 진행한다.
3. 수동 조작으로 돌아가려면 최신 전투 버전과 턴으로 `enabled=false`를 보낸다. 자동전투 중에도 항복할 수 있다. `battle.units[0].automaticPlay`가 참일 때만 지속 자동전투가 활성화된다.
4. 실시간 연결 종료, 세션 교체 또는 만료 시 worker가 다음 행동 전에 자동전투를 중단한다. 비정상 종료로 연결 종료 통지를 받지 못하면 마지막 연결 갱신 후 최대 5초 동안 연결이 유효하다. 재접속 후 직접 다시 켜야 한다.

이 전투는 공개 필드용 기본 턴 규칙을 사용한다. 기존 전투 형식 변환, 접속 종료 후 무인 플레이, 방어구 마모는 지원하지 않는다. 기존 서버에서 진행 중인 전투는 전환 전에 기존 서버에서 마쳐야 한다.

### 오픈월드 도시 공방과 야외 장비

오픈월드 캐릭터는 도시 공방에서 기존 제작 계약과 수령 절차로 다음 품목을 얻는다. 공방 계약에는 해당 도시의 유효한 시민권이 필요하다. 공개 샘플 공방의 기본 목록에서는 제외한다. 장비는 장신구 칸에 장착하고 내구도가 남아 있을 때만 적용하며 같은 효과는 중첩되지 않는다.

| 품목 | 효과 |
|---|---|
| 해부용 단검 | 전투 시작 시 선정된 해부 담당자가 해부 1레벨 이상이면 일반 기본 공격 처치의 보존 판정에 1레벨을 더한다. 현재 3레벨에서 온전한 재료가 된다. 획득 확률은 유지한다. |
| 슬라임 푸딩 | HP 3을 회복한다. 최대 HP에서는 소모하지 않는다. |
| 갈대 장화 | 진흙과 갈대밭의 추가 비용이 발생할 때 1 FP를 줄인다. 기본 비용과 발생 확률은 유지한다. |
| 휴대용 야영천 | 야외에서 직접 시작한 휴식의 회복량이 분당 1 HP 늘어난다. |
| 몬스터 유인향 | 야외에서 개인 표식을 설치한다. 같은 채널에서 표식과의 거리가 2칸 이내일 때 자신에 대한 선공 감지 반경이 1칸 늘어난다. 도로 보호는 유지한다. |
| 별빛 관측경 | 문해와 정찰 조건을 충족하면 1칸 더 멀리 정찰할 수 있다. 실제 거리로 성공률을 계산한다. |

기존 전투 저장에 `dissectionSnapshot.knifeBonus`가 없거나 개인 표식에 `definitionId`가 없으면 추가 효과를 적용하지 않는다. 유인향은 기존 경로 표식과 같은 `PLACE_MARKER` 동작을 사용하며 사용 가능 시간은 제작 배치의 `validSeconds`를 따른다.

### 가방과 공개 필드 공방

기존 PostgreSQL 설치는 관리자가 `python -m app.game_roles --api sample_api --worker sample_worker`를 다시 실행해 API 역할에 제작 계약과 장비 이력 권한을 부여한다. DB 스키마 추가는 없다. 기존 서버의 쓰기가 중지된 환경에서 사용한다.

`GET /v1/game/equipment?includeRefining=true`로 선택된 캐릭터의 재료·정제 재료·소모품, 무게, 장비와 장착 슬롯을 조회한다. 장비는 50개씩 반환한다. 다음 페이지에는 `nextCursor`를 `after`에 넣는다. `GET /v1/game/equipment/{instanceId}/history`는 본인 장비의 최근 이력 50건을 반환한다.

공개 공방 경로는 `/v1/game/workshops/community`다. 이 공방은 위치 제한 없이 열린 채널의 기존 `FIELD` 캐릭터에게 기본 레시피를 제공한다. 기존 도시별 시설 이용 조건이나 등급 제한을 적용하지 않으므로 공식 경제를 운영하는 DB에 그대로 연결하지 않는다. 기존 도시의 미수령 계약은 처리하지 않는다.

| 작업 | 공방 경로 뒤에 붙이는 요청 |
|---|---|
| 품목 조회 | `GET /refining-catalog`, `GET /catalog` |
| 정제 견적 | `GET /refining-quote?collectionId=timber&grade=low&quantity=3` |
| 제작 견적 | `GET /quote?kind=craft&targetId=training-longsword` |
| 회복식 견적 | `GET /quote?kind=consumable&targetId=gel-ration&quantity=1` |
| 수리 견적 | `GET /quote?kind=repair&targetId={instanceId}` |
| 계약 생성·미수령 목록 | `POST` 또는 `GET`으로 `/refining-contracts` 또는 `/contracts` 호출 |
| 수령 | `POST /refining-contracts/{contractId}/claim`, `POST /contracts/{contractId}/claim` |

1. 견적 요청에 사용한 인자에 새 UUID인 `requestId`, 응답의 `quoteToken`, `playerVersion`을 넣은 `expectedVersion`을 추가해 JSON으로 계약을 생성한다. 수리는 장비를 해제하고 `expectedInstanceVersion`에 견적의 `instanceVersion`을 넣는다.
2. 계약 시 비용과 재료가 차감된다. 계약 생성 후 취소는 지원하지 않는다. 접속을 종료해도 시간이 흐른다. 서버 시각이 `readyAt`에 도달하면 최신 플레이어 `expectedVersion`을 보내 수령한다. 정제 외에는 `kind`도 보낸다. 재시도 시 원래 요청 본문을 유지한다.
3. `POST /v1/game/equipment/loadout`에 새 `requestId`, 플레이어 `expectedVersion`, `slot`, `instanceId`, `expectedInstanceVersion`을 보낸다. 해제할 때 마지막 두 값은 null이다. 장비 수치는 다음 전투에 반영한다. 기본 공격 후 주 무기가 마모될 수 있으며 내구도가 0이 되면 다음 행동부터 보너스가 사라진다.
4. `POST /v1/game/consumables/use`에 새 `requestId`, 플레이어 `expectedVersion`, `itemId`를 보내 회복용 소모품을 사용한다. 체력이 가득 찬 경우에는 차감하지 않는다.

도시 공방은 중간재와 소모품을 생산 배치별로 관리한다. 가방의 `production-batch:<batchId>`를 `itemId`로 사용하면 해당 배치의 회복량이나 개인 표식 유지 시간이 적용된다. 응급처치에는 붕대의 `batchId`를 보낸다.

### 가람편·맵 전환·도시 입장

기본 채널을 초기화한 뒤 관리자가 `python -m app.game_roles --api sample_api --worker sample_worker`를 다시 실행한다. API는 맵 전환 시 플레이어의 채널과 이벤트 세대(epoch)를 함께 변경한다. 필드 설정과 동일한 DB 환경에서 다음과 같이 삽화 폴더만 추가로 읽기 전용 연결한다.

```sh
export SLIME_MAP_ASSET_ROOT="$(cd ../slime-assets/assets/maps && pwd)"
export SLIME_STORY_ASSET_ROOT="$(cd ../slime-assets && pwd)"
docker compose -f compose.postgres.yaml -f compose.fields.yaml -f compose.story.yaml up --build -d
```

**맵 이동**

1. `GET /v1/maps/current`에서 현재 맵의 지형, 통행 차단 칸, 연결 목록, 경비센터와 도시 시설 입구를 확인한다. 필드에서는 기존 이동 명령으로 게이트 위까지 이동한다.
2. 도시 진입에는 본인 명의의 유효한 시민권 또는 여행자증명서가 필요하다. 경비센터 칸에서 `GET /v1/game/guard-centers/{guard}/traveler-permit-quote`로 발급 비용을 확인한다. 같은 경비센터의 `POST /v1/game/guard-centers/{guard}/traveler-permit-purchases`에 새 UUID인 `requestId`, 현재 `me.version`인 `expectedVersion`, 견적의 `policyVersion`, `priceP`, `expiresAt`을 넣은 `quotedExpiresAt`을 보낸다. 현재는 코인 결제만 지원한다.
3. `POST /v1/maps/transitions`에 새 `requestId`, 최신 `expectedVersion`, 현재 게이트의 `connectionId`를 보낸다. 가람편 `initial` 시즌의 기본 이동 범위는 18곳이며 69번 장면을 마치면 원정지 12곳이 추가로 열린다. 도시 입장에는 시민권이나 여행자증명서가 필요하다. 이동 후 도착 맵의 기본 채널과 반대편 게이트에서 시작하며 실시간 연결은 새 스냅샷을 받는다. 도시에서도 `POST /v1/game/moves`를 사용한다.

**이야기 진행**

- `GET /v1/game/story/opening`에서 오프닝 삽화 순서를 확인한다. 삽화 요청은 발행본에 있는 ID만 허용하며 파일 해시가 맞지 않으면 전송하지 않는다.
- `GET /v1/game/state`의 `me.storyPrologue`에서 현재 단계와 목표 위치를 확인한다. `POST /v1/game/story/prologue`에 새 UUID인 `requestId`, `expectedVersion`, 현재 단계의 `requestId`를 옮긴 `stepRequestId`, `action`을 보낸다. 선택과 조사 단계는 각각 `options`와 `targets`의 ID를 행동으로 사용한다. 다른 단계는 응답에 표시된 행동을 보낸다.
- 가람편에서 계정 닉네임과 주인공 이름은 구분한다. 장면에 따라 앞선 낭독문 `readingTurns`, 등록된 화자 초상 `speakerPortrait`, 인물 배치 `fieldStage`를 함께 제공한다.
- 전투 행동은 서버에서 별도 1인 전투를 시작한다. 이후 기존 전투 명령을 사용한다. 서버가 승패와 항복 결과에 따라 이야기 단계를 변경한다. 일반 사냥 보상은 지급하지 않는다.
- 공개 실행본의 진행 상태는 플레이어 데이터의 `garamPlayback`에 저장한다. 기존 `storyPrologue` 저장값은 자동 변환하지 않으며 공개 체크포인트가 없으면 오프닝부터 시작한다. 발행본과 체크포인트가 맞지 않으면 진행을 차단한다.

현재 범위에는 도시별 상점·길드·공방 서비스, 신규 시민권 구매, 물물교환, 채널 혼잡도에 따른 자동 분산, 스토리 동료 AI와 업적·보상 정산이 포함되지 않는다.

### PostgreSQL 맵·전투 채팅

기존 설치는 관리자가 `python -m app.game_roles --api sample_api --worker sample_worker`를 실제 역할 이름으로 다시 실행한다. API와 worker를 함께 갱신한다. 브라우저에서 연결할 때는 `SLIME_REALTIME_ORIGINS`에 허용할 출처를 쉼표로 구분해 지정한다.

1. 공개 샘플 월드에 입장하거나 기존 필드 캐릭터를 선택하고 인증 헤더로 `POST /v1/chat/tickets`를 호출한다. 티켓은 30초 동안 한 번만 쓸 수 있다.
2. `/v1/chat/realtime` WebSocket에 연결한 뒤 5초 안에 `{"protocolVersion":2,"ticket":"발급받은 값"}`을 전송한다. 30초보다 짧은 간격으로 `{"type":"heartbeat"}`를 보낸다. 방이 바뀌면 티켓을 새로 발급받는다.
3. `POST /v1/game/messages`에 UUID인 `requestId`, 샘플의 `revision` 또는 필드의 `me.version`을 담은 `expectedVersion`, 1~200자의 `text`를 보낸다. 전송 간격은 2초다. 응답이 유실되면 같은 요청을 그대로 재전송한다. 채팅은 게임 진행 버전을 변경하지 않는다.

맵 채널과 개인 전투의 대화는 분리된다. 방별로 최대 200건을 저장하며 최근 24시간 중 사용자 메시지 최대 50건을 전송한다. worker가 1분마다 만료된 대화를 배치로 정리한다. 외부 연동이 없으면 기본 인증과 방 참가 검사를 거쳐 채팅할 수 있다.

### 개인 전투 관전과 공동 채팅

같은 채널의 필드 캐릭터는 `GET /v1/game/state`에서 전투 중인 몬스터의 `spectatableBattleId` 또는 `storyBattles` 목록을 확인한다. API와 worker는 함께 갱신한다.

| 경로 | 사용 방법 |
|---|---|
| `POST /v1/game/spectating/join` | `requestId`(UUID), `expectedVersion`(현재 `me.version`), `battleId`, `monsterId`를 보낸다. |
| `POST /v1/game/spectating/leave` | 입장과 같은 형식에서 `monsterId`를 빼고 새 요청 ID와 최신 버전을 사용한다. |
| `POST /v1/game/spectating/messages` | 퇴장 요청 형식에 `text`를 추가한다. 일반 채팅과 2초 전송 간격을 공유한다. |
| `GET /v1/game/spectating/{battle_id}/messages` | 진행 중인 전투의 참가자와 해당 전투를 관전 중인 캐릭터만 공동 대화의 최근 24시간 내 최대 50건을 읽을 수 있다. |

스토리 전투 종료 시 `lastResult.storySceneId`와 `me.lastResult.storySceneId`는 전투가 시작된 장면을 가리킨다. 일반 전투에서는 이 필드를 생략한다. 이전 결과는 전투 ID·참가자·종료 상태·승패가 일치하는 저장 전투에서만 조회 시 보완한다. 저장 원본과 보상은 변경하지 않는다. 마지막 행동의 순번·대상·피해량과 종료 시 대상의 체력 소진이 확인되지 않으면 과거 결정타를 추정하지 않는다.

승패를 결정한 타격이 기록된 경우 `lastResult.finalAction`은 전투 로그와 동일한 실행 ID와 타격 결과를 전달한다. 클라이언트는 직접 관찰한 같은 전투에서만 마지막 행동을 재생하고 `presentationHits[].targetHealthDepleted`로 퇴장을 표시한다. 도주하거나 타격 기록이 없는 경우 생략한다.

인간형 스토리 적은 `appearance=human`, 기본 `sizeClass=medium`이며 개별 시트는 `monsterTypeId`로 선택한다. 이전 저장 전투의 외형 ID도 참가자와 관전자 응답에서 같은 형식으로 변환한다.

전투 화면은 `battle.field.cells`의 각 칸에서 `{"column":0,"row":0,"terrain":"grass"}`처럼 좌표와 지형을 직접 읽는다. 높이는 `elevations[row][column]`, 통행 제한과 연결은 `blocked`, `ramps`, `bridges`로 확인한다. 기존 저장 전투도 조회 시 같은 형식으로 변환한다.

관전 화면은 `spectating`에서 유닛 위치와 최근 행동을 읽는다. 공동 대화는 `spectatorChatRevision`이 바뀔 때 별도로 조회한다. 게임 상태에는 대화 본문을 포함하지 않는다. 전투가 끝나면 공동 대화를 삭제하고 관전자에게 `me.spectatorResult`로 결과를 전달한다. 결과 확인 후 퇴장 요청으로 닫는다. 채널을 이동하거나 직접 전투에 들어가면 관전이 해제된다.

관전자의 `skills.monster_lore`가 1 이상이면 몬스터의 체력 단계만 표시한다. 최대 체력의 절반을 초과하면 `HIGH`, 절반 이하면 `LOW`, 0이면 `DEFEATED`다. 인간형 상대와 최대 체력 기록이 없는 기존 전투에서는 단계를 생략한다. 스토리 인물은 저장된 번역 이름과 인간형 외형을 사용한다. 기존 캐릭터에 저장된 관전 결과도 같은 퇴장 API로 닫을 수 있다.

### PostgreSQL 기존 파티와 대여 편성 관리

기존 설치는 관리자 계정으로 `python -m app.game_roles --api sample_api --worker sample_worker`를 실제 역할 이름에 맞춰 다시 실행하고 API와 worker를 함께 갱신한다. 기존 월드 프로세스를 종료한 뒤 사용한다.

- `POST /v1/game/party/commands`에 UUID인 `requestId`, 현재 `me.version`인 `expectedVersion`, `action`을 보낸다. `LEAVE`로 탈퇴하면 남은 첫 파티원이 파티장을 승계한다. 파티장은 `KICK`과 `targetId`로 다른 구성원을 추방하거나 `DISBAND`로 해산할 수 있다. 전투·정산 중에는 변경할 수 없다.
- 파티 구성 변경 시 관련 조우 예약과 기존 초대를 정리한다. `party`에는 파티 ID, 파티장, 구성원 ID가 들어간다. `members`는 같은 채널에서 위치가 확인된 해당 파티원의 공개 정보다. 다른 명령과 충돌해 `PARTY_LOCKED`가 반환되면 상태를 다시 확인한다.
- 온라인 파티의 `CREATE`, `INVITE`, `ACCEPT`는 기존 서버 정책에 따라 HTTP 409와 `ONLINE_PARTY_UNAVAILABLE`을 반환한다. 길드 대여 편성과 전투 참가 자격 조회를 제공한다. 참가 가능한 대여 동료는 전투 시작 시 자동 배치된다.
- `POST /v1/game/borrowed-party/{loanId}/remove`에 `requestId`와 `expectedVersion`을 보낸다. 선택한 캐릭터의 `me.borrowedPartyLoanIds`에서 해당 대여만 빼고 계약 만료 시각은 유지한다. `GET /v1/game/borrowed-party-results/{requestId}`로 같은 캐릭터의 처리 결과를 확인한다. 전송 결과가 불확실할 때는 요청 ID와 본문을 그대로 재사용한다.

### 길드 모집과 대여 계약

PostgreSQL 필드 캐릭터의 현지 시민권과 도시 에셋이 필요하다. 기존 설치는 관리자 계정에서 실제 역할 이름에 맞춰 `python -m app.game_roles --api sample_api --worker sample_worker`를 실행한다. API에는 모집 등록과 계약 생성·조회 권한을 부여한다. 공개 샘플 월드와 SQLite 기동 절차는 그대로 유지한다.

1. 현지 시민권을 가진 캐릭터로 해당 도시 길드 출입구에 선다. 여행 허가증만으로는 모집할 수 없다. 시설 ID는 도시 배치의 `facilityId`를 사용한다.
2. 후보로 등록할 때는 `POST /v1/game/guilds/{facility}/registration`에 `registered`와 현재 캐릭터의 `expectedVersion`을 보낸다. 등록 해제는 현장을 떠난 뒤에도 가능하다. 내 등록 목록은 `GET /v1/game/guild-recruitments`에서 조회한다.
3. 차용자는 `GET /v2/game/guilds/{facility}/party-candidates`에서 등록 후보와 길드 기본 후보를 확인한다. 다음 페이지는 `after`에 `nextCursor`를 넣어 요청한다. 길드 기본 후보는 첫 페이지에만 표시된다.
4. `POST /v2/game/guilds/{facility}/party-members`에 후보의 `playerId`, 새 UUID인 `requestId`, `expectedVersion`을 보낸다. 응답 유실 시 같은 본문을 재전송하거나 편성 결과 API에서 영수증을 조회한다. 편성에서 제외한 뒤 유효 기간 내에 다시 등록하면 기존 계약을 사용한다.
5. `GET /v2/players/me/loans`에서 계약과 체력 상태를, `GET /v1/game/borrowed-party/participation`에서 편성된 대여 인원의 참가 가능 여부와 제외 사유를 확인한다. 목록 조회는 체력 원본을 갱신하지 않는다.

현재 공개 원장 기준으로 파티는 본인 포함 4명, 플레이어별 동시 차용자는 3명까지다. 대여 기간은 7일이다. 시작 잔고를 제외하고 시즌 조정을 반영한 누적 CP를 사용하며, 계약 당시 후보의 CP가 현재 파티장 CP의 80~120% 범위에 있어야 한다. 만료, 다른 전투 참가, 회복 대기, 성장 기록 누락 또는 CP 범위 초과 시 참가 대상에서 제외한다.

### 대여 동료 전투와 미접속 처리

기존 PostgreSQL 설치에서는 관리자가 실제 역할 이름으로 `python -m app.game_roles --api sample_api --worker sample_worker`를 다시 실행하고 API와 worker를 함께 갱신한다. 대여 계약 상태 갱신, 정원 반환 기록, 보상 분배와 보관함 만료 처리에 필요한 권한을 부여한다.

- 필드 조우, 이동 중 자동 조우, 스토리 전투를 시작할 때 편성된 계약의 참가 자격을 다시 검사한다. `battle.units`에는 참전한 동료가, `battle.excludedSupporters`에는 제외된 동료와 사유가 표시된다. 시작 칸이 부족하면 전투를 시작하지 않는다.
- 플레이어가 턴을 끝내면 살아 있는 대여 동료들이 편성 순서로 행동한다. 기본 행동은 가까운 적에게 접근하거나 공격하는 것이다. 등록된 패턴은 자신·아군의 체력 조건과 공격, 접근, 턴 종료 규칙을 순서대로 적용한다. 패턴이 있는 동료는 장비 중량을 반영한 행동력(`ap`, `maxAp`) 안에서 공격·회복·보호·자리 교대 등을 수행한다. 레벨, 장착 무기, 내구도, 사거리 조건을 충족하지 못하거나 현재 턴 엔진이 지원하지 않는 스킬은 건너뛴다.
- 대여 동료의 체력과 주 무기 내구도는 전투 종료 시 해당 계약에 저장한다. 원본 캐릭터와 계약 시작 시점의 사본은 유지한다. 전투 중 계약이 만료돼도 시작한 전투는 정산한다. 미접속 중에는 전투와 별도 휴식 상태에 있지 않은 유효 계약의 체력을 분 단위로 회복한다.
- 전투 시작 때 참전한 대여 동료마다 10면 주사위 한 면을 배정한다. 정산할 재료 한 개마다 한 번 굴려 해당 동료의 소유 계정이나 길드에 지급하고 나머지는 플레이어가 받는다. 코인은 분배하지 않는다. 결과는 `rewardDistribution`에서 확인한다.
- 계정 보상은 7일간 보관한다. `GET /v1/accounts/me/rewards`로 목록을 조회하고 다음 페이지는 `after`에 보상 ID를 지정한다. `POST /v1/accounts/me/rewards/{rid}/claim`으로 개별 수령하거나 `POST /v1/accounts/me/rewards/claim-all`로 일괄 수령한다.
- 기존 편성을 공개 서버에서 처음 확인하거나 새로 편성하면 접속 기록을 시작한다. 캐릭터를 확인하는 인증 요청과 실시간 상태 동기화가 기록을 갱신한다. 마지막 기록에서 30초의 연결 유예와 24시간이 지나면 worker가 매분 최대 100명씩 처리한다. 재접속 때도 기한을 확인한다. 유효 계약은 만료 시각을 앞당겨 정원을 반환하고 `game.party_loan_releases`에 원래 만료 시각을 남긴다. 편성 해제 사유는 `me.lastPartyDisband`에서 확인한다.

## Python 엔진 관리

격자 좌표·방향·점유 셀, 교량과 경로 탐색, 전투 배치와 피해 추첨의 원본은 공개 `slime-engine` 저장소의 `python/slime_engine/`이다. 체급·체력·보상은 서버 도메인이 결정한다. 서버는 지형 원장을 읽고 이동 비용을 정하며 추첨 순번과 결과를 함께 저장한다.

이동 비용은 엔진에서 계산한다. 미리보기에서는 난수를 쓰지 않는다. 추가 비용 확률이 0이면 추첨을 건너뛰고 100%이면 한 번 추첨한다. 필드는 추첨값과 FP 차감을 기록하고 전투는 추첨 순번과 AP 차감을 함께 저장한다. 호위 AI가 평가할 공격 대상과 스킬 배율은 서버가 결정하고 엔진은 누적 피해의 기대값과 쓰러질 확률을 계산한다.

서버 루트에서 설치한다. `requirements.txt`는 `vendor/`에 포함된 Wheel을 직접 지정한다. 엔진 저장소나 별도 패키지 인덱스가 필요하지 않다. 다른 Python 의존성은 기존처럼 pip로 설치한다. Docker와 개발 환경 setup은 설치 전에 엔진 경로와 체크섬을 확인하고 설치 후에는 Wheel과 설치된 소스를 대조한다. 수동 설치 예시의 `--repair` 옵션은 Linux 가상환경 전용이다.

엔진을 변경할 때는 원본 저장소의 배포 절차에 따라 `python/build_wheel.py`를 실행한다. 검증된 Wheel 한 개와 `SHA256SUMS`, `engine_distribution.py`를 함께 교체하고 `requirements.txt`의 파일명을 맞춘다. 가상환경에 다시 설치한 뒤 `python -m unittest discover -s tests`와 `bash scripts/test_postgres.sh`를 실행한다. 격자와 전투 계산은 `slime_engine`에서, 서버 규칙은 `app.domain`에서 직접 가져온다.

### 짧은 지문과 대사를 그림 없이 표시하기

`bindings.illustrations.screens`의 단계 또는 `bindings.narration`의 개별 발화에 예약값 `text-only`를 지정한다. 단계 지시는 해당 단계 전체에 적용되며 발화별 그림이 우선한다. 개별 발화 지시는 다음 발화로 이어지지 않는다. 다음 예에서 첫 두 줄은 화자와 글만 보이고 마지막 줄에 문 그림이 나타난다.

```json
{
  "illustrations": {"screens": {"arrival": "door"}},
  "narration": {"arrival": [
    {"op":"say", "actor":"지문", "text":"발소리가 멎었다.", "picture":"text-only"},
    {"op":"say", "actor":"안내인", "text":"여기예요.", "picture":"text-only"},
    {"op":"say", "actor":"지문", "text":"문이 열렸다."}
  ]}
}
```

`door`는 장면 팔레트에 등록한다. `text-only`는 팔레트나 에셋 잠금에 등록하지 않는다. 응답의 `textOnly: true`는 해당 화면의 기본 삽화와 초상화를 숨긴다. 기존 그림 생략과 단계별 `hold`의 상속 규칙은 유지한다.

## PostgreSQL 이미지 이관

개발은 기존 Compose 명령을 유지한다. 배포 후보는 Docker Compose의 `!reset` 지원 버전으로 검증한다. 로컬 샘플은 `docker build --target postgres-game -t game:review .`로 빌드한다. 맵과 가람편 그림이 필요한 경우 Python 의존성을 설치한 빌드 호스트에서 `python -m scripts.build_game_world /path/to/assets-repository game:review`를 대신 실행한다. 잠금에 맞는 맵, 장면에서 참조하는 삽화, 초상화와 최소 색인만 포함한다. 원본 저장소 전체나 개발자별 .local 데이터는 이미지로 보내지 않는다. 이미지 배포 권한은 별도로 확인한다.

1. `bash scripts/test_compose_migration.sh game:review`로 임시 DB에서 마이그레이션 재실행, 역할 분리, 대기 상태, API 준비와 worker 종료를 확인한다. 로컬 Docker 이미지의 RepoDigests가 필요하다. `python -m unittest discover -s tests -p release_compose_cases.py`로 Compose와 Kubernetes 설정 및 거부 사례를 검사한다.
2. 검증한 이미지를 레지스트리에 게시한 뒤 저장소 경로를 `GAME_REPOSITORY`, 레지스트리의 manifest digest에서 sha256:을 제외한 64자리 16진수를 `GAME_SHA256`에 지정한다. 로컬 이미지 ID와 구분한다. 릴리스 기록에 소스 리비전, 대상 CPU, 맵 잠금 해시, DB 이력, 설정 버전과 직전 복구 digest를 함께 보관한다.
3. 기존 PostgreSQL 실행 환경의 외부 DB 주소·포트·이름, 역할별 사용자와 비밀번호 파일, 허용 출처 `SLIME_REALTIME_ORIGINS`를 지정한다. 배포 기본값은 prod와 추가 보호 on이다. 보호 모듈이 없는 공개 샘플 검증은 `SLIME_SECURITY_MODE=off`를 명시한다. 공식 환경에서는 보호 모듈을 결합한 이미지를 사용한다.
4. 아래 검사를 통과해야 기동한다. 배포 호스트에는 Compose 파일, 설정과 비밀 파일만 필요하다. 기존 호스트 마운트용 fields·story 오버레이는 결합하지 않는다.

```bash
mkdir -p .local
python3 scripts/render_game_release.py > .local/game-candidate.json
docker compose -f compose.postgres.yaml -f compose.release.yaml --profile active pull
```

### 점검 전환

대상은 별도 호스트 또는 격리된 네임스페이스에서 준비한다. 점검 진입 후 기존 연결과 예약 작업을 정리하고 이전 worker의 재기동과 DB 쓰기를 차단한다. DB 이동 시 최종 백업을 복원하고 잔액·작업·영수증을 대조한다. 기존 DB에 새 스키마를 적용하기 전에는 직전 이미지와의 호환성을 확인한다.

마이그레이션 담당자만 `GAME_MIGRATION_USER`와 `GAME_MIGRATION_PASSWORD_FILE`을 설정한다. 전용 로그인 역할은 미리 생성한다. 아래 명령은 DB를 변경한다.

```bash
docker compose -f compose.migrate.yaml run --rm migrate
docker compose -f compose.migrate.yaml run --rm migrate python -m app.game_roles --api "$GAME_API_USER" --worker "$GAME_WORKER_USER"
```

- 단일 호스트에서는 `docker compose -f compose.postgres.yaml -f compose.release.yaml --profile active up -d --no-build --wait`로 기동한다. active를 빼면 새 worker는 기동하지 않는다. 이미 실행 중인 worker를 중지하려면 같은 파일과 프로필로 `stop worker`를 명시한다.
- Kubernetes 후보 JSON은 두 Deployment의 복제본 수가 0인 최초 이관용이다. 운영 중인 네임스페이스에 다시 적용하면 서비스가 중단된다. 입력에 포함된 DB 주소와 사용자명은 비공개로 관리한다. 대상 네임스페이스에 game-api와 game-worker Secret을 각각 password 키로 준비한다. 클러스터에서 서버 측 dry-run 후 이미지 접근, 자원 한도, 외부 TLS·WebSocket 경로와 네트워크 정책을 검증한다. DB 변경은 아래의 별도 Job 또는 앞의 단일 호스트 절차 중 하나로 마친다. 기존 쓰기 차단을 확인한 뒤 worker와 API를 각각 1개로 시작한다.
- /healthz는 프로세스 상태다. /readyz는 DB와 worker 설정 일치를 확인하지만 이전 worker의 최근 신호도 읽을 수 있다. 기존 신호 만료 후 새 worker 동작과 결과 저장·재접속을 확인한 다음 트래픽을 연다. 새 쓰기 전에는 대상을 차단하고 이전 환경으로 복귀할 수 있다. 새 쓰기 후에는 현재 DB와 호환되는 이미지로 복귀한다. 이전 DB를 재사용하려면 변경분을 먼저 반영하고 대조한다.

Kubernetes DB 담당자는 일반 배포 설정과 마이그레이션 설정을 함께 준비한 뒤 `python3 scripts/render_game_release.py --migration > .local/game-migration.json`을 실행한다. 별도 game-migrate Secret의 migration 키를 사용한다. 이 Job은 일시 중지 상태이며 재시도 횟수는 0이다. 같은 이름의 기존 Job과 실행 이력을 먼저 확인한다. 백업과 대상 DB 확인 후에만 재개하고 성공 여부와 적용 이력을 대조한다. app.db는 스키마만 관리하므로 역할 권한은 별도로 반영한다. 마이그레이션을 API·worker 시작 명령에 추가하지 않는다.

## 전투 액션 편성

캐릭터와 몬스터는 `ledger/skills/actions.yaml`과 검술 카탈로그를 공유한다. 몬스터 원장 `ledger/monsters/skills.yaml`과 `skill-variants.yaml`은 버전 2부터 각 프로필에 `battleActionLoadout` 배열이 필요하다. 예를 들어 신체활동 1인 슬라임은 `["body_check"]`를 장착한다. 빈 배열은 슬롯 전체 해제이며 기본 행동은 유지한다. 이전 전투는 저장 사본으로 이어간다.

서버와 원장 버전을 함께 배포하고 자기 대상 효과를 지원하는 클라이언트를 사용한다. 공개 샘플 검사는 저장소 루트에서 `python3 -m unittest tests.test_common_actions tests.test_skill_loadout`으로 실행한다.

## 스킬 성장 조건

`ledger/skills/index.yaml`의 `growthRequirements`에 모든 스킬의 최소 능력치와 선행 스킬을 정의한다. 각 키는 기본 능력치 또는 스킬 ID이며 곡선은 `app/domain/skill_growth.py`에서 목표 레벨에 맞춰 계산한다. 예를 들어 길바람 6→7은 신체 4, 신체활동 4가 필요하다. 비용이나 조건이 부족하면 SP와 레벨을 유지한다. 현재 보유 스킬의 부족 항목은 `skillGrowthShortfalls`로 조회한다. 몬스터는 로드 시 전체 보유 스킬을 검사한다. 기존 캐릭터의 습득 이력과 진행 중 전투는 유지한다.

`python3 -m unittest tests.test_skill_growth tests.test_common_actions`로 확인한다. 이 규칙은 PostgreSQL 게임의 성장 명령에 적용하며 독립 SQLite 샘플은 기존 입력을 유지한다.

### 강화마법과 약화마법

이슬온 서점의 스킬카드로 0레벨을 습득하고 지성 2·영성 2부터 성장한다. 1·4·7레벨 액션은 각각 4·5·6 AP로 다음 유효 직접 피해를 3·5·7만큼 한 번 줄인다. 대상의 다음 차례가 끝나면 만료된다. 전투 응답의 `magicBarrier`와 `magicWeakness`는 각각 받는 피해와 가하는 피해의 감소량이다. 대상 미리보기에도 같은 필드를 사용한다. `python3 -m unittest tests.test_support_magic`로 확인한다.

## 지식과 액션 전수 정책

SQLite 샘플은 기존 규칙으로 실행한다. 게임 원장은 32개 지식과 전투 액션 30개를 적용한다. 발행 목록에 `ledger/skills/knowledge.yaml` 문서(`config.knowledge.index`)를 등록한다. 문서의 `data` 예시는 [공개 시작 구성 테스트](tests/test_learning_start.py)와 [전수 테스트](tests/test_action_learning.py)에 있다.

- `mappingVersion`, `definitions`, `legacyMapping`으로 입문·승급 조건과 기존 숙련의 대응을 정의한다. `actionKnowledge`, `actionLessons`, `cardExercises`로 실행 정의와 전수 경로를 연결한다. 카드만 사용하면 과제가 남는다.
- `startingKnowledge`는 승인된 시작 경로에 적용한다. `entryLessons` 10종은 입문 시 기존 성장 목록과 지식을 함께 등록한다. `independentStudies` 5종은 교습 화면에서 성장하며 `actionDrills`는 전수 과제다. `monsterProfiles`는 등록된 35종, `reserveProfiles`는 출현시키지 않는 10종의 조건 검증에만 쓰인다. 기존 계정은 정책 파일 추가만으로 이관되지 않는다. [이관 계획](app/application/knowledge_migration.py)과 [단계별 대조](app/application/knowledge_rollout.py)는 사본을 반환하며 DB에 쓰지 않는다.
- 이관 기록의 `knowledgeLevels`와 `knowledgeGrowthBaselines`는 기존 `skills` 및 성장 기준선과 함께 보관한다. `learnedActions`에는 전수 근거를 기록한다. 정책 지문 불일치 시 보유 동작은 유지하고 학습 쓰기를 차단한다.
- 본인 조회의 `learnedActionIds`는 보유 목록이다. 명시한 `battleActionLoadout`이 없을 때만 `inheritedBattleActionIds`로 구형 편성을 보여 준다. 빈 배열은 전체 해제다. 전투 중에는 시작 시점 사본을 우선한다.
- POST 요청은 `/v1/game/knowledge/study`, `/v1/game/actions/practice`, `/v1/game/battle-reviews`를 사용한다. [요청 형식](app/postgres_game_items.py)과 [실제 요청 예시](tests/postgres_game_cases.py)를 참고한다. 같은 명령을 재시도할 때 요청 ID와 본문을 유지한다.

서버 가상 환경에서 다음 검사를 실행한다. 두 번째 명령은 Docker로 일회성 PostgreSQL을 띄워 저장 실패와 동시 전수를 검사한다. 인자를 생략하면 전체 PostgreSQL 검사를 실행한다.

```sh
python -m unittest tests.test_learning_start tests.test_action_learning tests.test_knowledge_migration tests.test_knowledge_rollout tests.test_skill_loadout
bash scripts/test_postgres.sh tests.postgres_game_cases.GameTests.test_learning_transactions tests.postgres_game_cases.GameTests.test_world_first_lesson
```

### 액션의 최소 공격력 가산치

스킬 정의의 액션 항목과 새 전투의 액션 사본은 선택 필드 `minimumAttackBonus`를 지원한다. 몸통박치기는 `{"actionId":"body_check","powerBasisPoints":12000,"minimumAttackBonus":1}`처럼 표시한다. 공격력 4라면 방어 차감 전 위력은 5다. 기존 전투 사본에 필드가 없으면 저장된 배율만 적용한다. 공개 예시와 미리보기·실행 대조는 `python -m unittest tests.test_common_actions`로 확인한다.
