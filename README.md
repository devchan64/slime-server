# SLIME 커뮤니티 서버

공개 샘플 월드에서 계정을 만들고 이동·전투·탐사를 할 수 있다. `app/`의 API가 로그인과 플레이어별 권한을 확인하고 worker가 탐사 보상을 정산한다. 두 프로세스는 같은 SQLite 파일을 사용한다. `slime_core/`에는 공통 게임 규칙이 있다.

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
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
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

프로젝트 팀은 서버 변경을 비공개 저장소에서 개발·검증한 뒤, 공개 샘플만으로 동작을 확인한 안정판을 이 저장소에 게시한다.

## 모델과 생성 에셋의 이용 조건

위 비영리 운영 허용은 이 프로젝트의 서버 코드에 관한 안내이다. SLIME 제작 도구에서 사용하는 AI 모델에는 각 배포자의 이용 조건이 적용된다. 모델을 내려받거나 실행·수정·재배포하는 사용자는 자신이 사용하는 기본 모델·체크포인트·LoRA별로 정확한 버전의 라이선스 원문을 직접 확인하고 준수해야 한다. 외부 생성 API를 사용했다면 생성 당시의 서비스 약관도 확인한다.

게임에 생성 이미지·음원 등을 포함할 때는 해당 에셋의 출처와 이용 조건을 확인한다. 모델 가중치의 재배포 허용 여부, 생성물의 게임 내 사용·재배포 허용 여부, 출처 표시와 동봉할 고지는 각각 확인할 항목이다. 확인한 조건은 해당 모델 또는 에셋의 배포 안내에 기록한다.
