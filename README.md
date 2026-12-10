# SLIME 커뮤니티 서버

이 공개 후보의 코드를 이용해 비영리 커뮤니티 서버를 운영하고, 그 운영에 필요한 코드를 수정할 수 있습니다.

현재 채널 주소를 정규화하는 공통 모듈을 포함합니다. Python에서 `app.channel_addresses.normalize_channel_address("AA022")`를 호출하면 `aa22`를 반환합니다.

## 샘플 월드 설정

Python 환경에서 `python3 -m pip install -r requirements.txt`로 YAML 로더를 설치합니다. `config/community-world.yaml`의 `spawnChannel`은 시작 채널, `fixedReward`는 고정 보상량입니다. 보상량은 0 이상의 정수입니다. 변경 후 레포 루트에서 다음 명령으로 설정을 확인합니다.

```bash
python3 -c 'from app.world_table import load_community_world_table; print(load_community_world_table("config/community-world.yaml"))'
```
