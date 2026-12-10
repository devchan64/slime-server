# SLIME 커뮤니티 서버

이 저장소의 코드를 이용해 비영리 커뮤니티 서버를 운영하고, 그 운영에 필요한 코드를 수정할 수 있습니다. 비영리 운영자는 별도 허가 없이 후원을 받을 수 있습니다. 수정판을 배포하거나 다른 이용자에게 서비스할 때의 소스 게시 의무는 [SLIME 비영리 소프트웨어 라이선스](LICENSE)를 따릅니다.

프로젝트 팀은 서버 변경을 비공개 저장소에서 개발·검증한 뒤, 공개 샘플만으로 동작을 확인한 안정판을 이 저장소에 게시합니다.

## 모델과 생성 에셋의 이용 조건

위 비영리 운영 허용은 이 프로젝트의 서버 코드에 관한 안내입니다. SLIME 제작 도구에서 사용하는 AI 모델에는 각 배포자의 이용 조건이 적용됩니다. 모델을 내려받거나 실행·수정·재배포하는 사용자는 자신이 사용하는 기본 모델·체크포인트·LoRA별로 정확한 버전의 라이선스 원문을 직접 확인하고 준수해야 합니다. 외부 생성 API를 사용했다면 생성 당시의 서비스 약관도 확인하세요.

게임에 생성 이미지·음원 등을 포함할 때는 해당 에셋의 출처와 이용 조건을 확인하세요. 모델 가중치의 재배포 허용 여부, 생성물의 게임 내 사용·재배포 허용 여부, 출처 표시와 동봉할 고지는 각각 확인할 항목입니다. 확인한 조건은 해당 모델 또는 에셋의 배포 안내에 기록하세요.

현재 채널 주소를 정규화하는 공통 모듈을 포함합니다. Python에서 `app.channel_addresses.normalize_channel_address("AA022")`를 호출하면 `aa22`를 반환합니다.

## 샘플 월드 설정

Python 환경에서 `python3 -m pip install -r requirements.txt`로 YAML 로더를 설치합니다. `config/community-world.yaml`의 `spawnChannel`은 시작 채널, `fixedReward`는 고정 보상량입니다. 보상량은 0 이상의 정수입니다. 변경 후 레포 루트에서 다음 명령으로 설정을 확인합니다.

```bash
python3 -c 'from app.world_table import load_community_world_table; print(load_community_world_table("config/community-world.yaml"))'
```

## 로컬 플레이어 인증

Python 가상환경에 의존성을 설치한 뒤 다음 명령을 레포 루트에서 실행합니다. 계정 생성 명령은 비밀번호를 터미널에서 입력받습니다. API와 계정 생성기는 같은 SQLite 파일을 사용합니다.

```bash
mkdir -p -m 700 .local
export SLIME_DATABASE_PATH="$PWD/.local/community.sqlite3"
python3 -m app.community_accounts "$SLIME_DATABASE_PATH" visitor
python3 -m uvicorn app.community_api:create_community_api --factory --host 127.0.0.1 --port 18080
```

`POST /v1/auth/community/login`에 `login_name`과 `password`를 JSON으로 보내면 한 시간 동안 유효한 접속 토큰을 받습니다. `POST /v1/auth/session`은 Bearer 토큰을 확인해 플레이어 ID와 세션 세대를 반환합니다.

## 샘플 월드 탐사

API와 같은 데이터베이스 경로를 지정한 두 번째 터미널에서 `python3 -m app.community_worker`를 실행합니다. 접속 토큰으로 `GET /v1/community/world`를 호출하면 시작 채널과 보유 코인, 현재 상태의 `revision`을 확인할 수 있습니다. `POST /v1/community/explorations`에 새 UUID인 `requestId`와 현재 `revision`을 보내면 탐사를 접수합니다. worker가 정산하면 보유 코인과 상태 버전이 갱신됩니다. 연결이 끊겼을 때는 같은 요청 ID로 재시도합니다.

## 공개 웹 클라이언트로 접속

공개 `slime-frontend`와 `slime-assets`를 같은 상위 디렉터리에 준비합니다. 서버 API와 worker를 실행한 뒤 프런트엔드에서 `npm ci`, `npm run dev -- --mode community`를 실행합니다. 브라우저에서 `http://127.0.0.1:8080`을 열고 생성한 계정으로 월드에 입장합니다. **탐사하기**를 누르면 worker 정산 후 보유 코인이 갱신됩니다. 월드를 나갔다가 같은 계정으로 접속해 잔액을 확인할 수 있습니다.

API와 같은 주소에서 정적 클라이언트를 제공하려면 프런트엔드에서 `npx vite build --mode community --outDir dist-community`로 빌드하고 API 시작 전에 `SLIME_CLIENT_DIST`를 해당 출력 디렉터리의 절대 경로로 지정합니다. 이 경우 브라우저에서 API 주소를 직접 엽니다.

## Docker로 API와 worker 실행

저장소 루트에서 `docker compose up --build -d`로 실행합니다. 두 서비스는 같은 데이터 볼륨을 사용합니다. `docker compose exec api python -m app.community_accounts /var/lib/slime/world.sqlite3 visitor`로 계정을 만들 수 있습니다. 샘플 테이블을 수정한 후 `docker compose restart api`로 다시 읽습니다. 호스트 포트는 `SLIME_API_PORT`로 변경할 수 있습니다.

Docker에서 빌드한 웹 클라이언트도 제공하려면 호스트의 출력 경로를 지정해 API에 읽기 전용으로 연결합니다. 별도의 웹 서버 없이 API 주소에서 게임에 접속할 수 있습니다.

```bash
export SLIME_CLIENT_DIST="$(cd ../slime-frontend/dist-community && pwd)"
docker compose -f compose.yaml -f compose.client.yaml up --build -d
```

필드에서 동서남북으로 한 칸씩 이동할 수 있습니다. 서버가 맵 경계와 통행 제한 셀을 검사하고 현재 위치를 저장합니다. 운영자는 `config/community-map.yaml`에서 크기·시작점·통행 제한 셀을 설정합니다. 기존 플레이어가 저장한 좌표는 맵 편집 시에도 유지되므로 사용 중인 필드를 축소할 때는 좌표 이관을 함께 준비합니다.

샘플 필드의 조우 좌표로 이동하면 **공격**을 선택할 수 있습니다. 공격 결과와 몬스터의 남은 체력은 플레이어별로 저장됩니다. 운영자는 `config/community-encounter.yaml`에서 조우 위치와 전투 수치를 설정합니다.
