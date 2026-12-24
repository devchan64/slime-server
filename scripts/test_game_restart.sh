#!/usr/bin/env bash
# 공개 에셋과 로컬 postgres-game 이미지로 격리된 Compose 프로젝트를 검사한다.
cd "$(dirname "$0")/.." || exit 1
set -euo pipefail
export SLIME_STORY_ASSET_ROOT="${SLIME_STORY_ASSET_ROOT:-$PWD/../slime-assets}"
export SLIME_MAP_ASSET_ROOT="${SLIME_MAP_ASSET_ROOT:-$SLIME_STORY_ASSET_ROOT/assets/maps}"
d=$(mktemp -d)
for name in admin api worker; do openssl rand -hex 24 >"$d/$name"; done
chmod 444 "$d/api" "$d/worker"
export GAME_API_PASSWORD_FILE=$d/api GAME_WORKER_PASSWORD_FILE=$d/worker GAME_API_USER=sample_api GAME_WORKER_USER=sample_worker DB_NAME=world_test DB_PORT=5432 DB_HOST=db
export COMPOSE_PROJECT_NAME=slimecheck$(openssl rand -hex 5)
cat >"$d/override.yaml" <<'YAML'
services:
  db:
    image: postgres:17.6-bookworm
    environment:
      POSTGRES_USER: slime
      POSTGRES_DB: world_test
      POSTGRES_PASSWORD_FILE: /run/secrets/admin
    secrets: [admin]
  api:
    image: ${GAME_TEST_IMAGE:-slime-postgres-game:local}
    ports: !override
      - "127.0.0.1::18080"
  worker:
    image: ${GAME_TEST_IMAGE:-slime-postgres-game:local}
secrets:
  admin:
    file: ${DB_PASSWORD_FILE}
YAML
export DB_PASSWORD_FILE=$d/admin
compose() { docker compose -f compose.postgres.yaml -f compose.fields.yaml -f compose.story.yaml -f "$d/override.yaml" "$@"; }
cleanup() {
  if [[ $? != 0 ]]; then compose logs --tail=12 api worker || true; fi
  compose down -v || true
  for file in api worker admin test.py override.yaml; do
    if [[ -f "$d/$file" ]]; then unlink "$d/$file"; fi
  done
  rmdir "$d"
}
wait_status() {
  for i in {1..90}; do
    if [[ "$(curl -s --max-time 2 -o /dev/null -w "%{http_code}" "http://127.0.0.1:$PORT/readyz")" == "$1" ]]; then
      return 0
    fi
    sleep 1
  done
  echo "준비 상태 HTTP $1 확인 실패" >&2
  return 1
}
trap cleanup EXIT
compose up -d --no-build db
for i in {1..25}; do if compose exec -T db pg_isready -h 127.0.0.1 -U slime -d world_test >/dev/null; then break; fi; sleep 1; done
compose run --no-deps --rm -T -e DB_USER=slime -v "$d:/tmp/test:ro" -e DB_PASSWORD_FILE=/tmp/test/admin --user 0 -v "$SLIME_MAP_ASSET_ROOT:/maps:ro" -e SLIME_MAP_ASSET_ROOT=/maps api python - <<'PY'
from app.db import connect,migrate
from app.game_roles import grant_game_roles
from app.postgres_accounts import create_account
from pathlib import Path
from psycopg import sql
migrate()
from app.postgres_game_world import initialize,load_worlds
worlds = load_worlds()
with connect() as db:
 assert initialize(db, worlds) == 30 and initialize(db, worlds) == 0
 print("Verified",len(worlds),"channels",sum(len(w["monsters"]) for w in worlds.values()),"monsters")
with connect() as db:
 for name in ['api','worker']:
  db.execute(sql.SQL('CREATE ROLE {} LOGIN PASSWORD {}').format(sql.Identifier('sample_'+name),sql.Literal(Path('/tmp/test/'+name).read_text().strip())))
 grant_game_roles(db,'sample_api','sample_worker')
 from psycopg.types.json import Jsonb
 import time
 pid=create_account(db,'walker',Path('/tmp/test/admin').read_text().strip())
 db.execute('INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)',(pid,'meadow',Jsonb(dict(mode='FIELD',name='walker',coins=100,materials={'hide':8},achievementSeasonId='first',version=0,fp=10,fpUpdatedAt=time.time(),fpLoginDate=None,position=dict(column=0,row=0)))))
 pid=create_account(db,'traveler',Path('/tmp/test/admin').read_text().strip())
 db.execute('INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)',(pid,'meadow',Jsonb(dict(mode='FIELD',name='traveler',coins=100,materials={'hide':8},achievementSeasonId='initial',version=0,fp=10,fpUpdatedAt=time.time(),fpLoginDate=None,position=dict(column=16,row=0)))))
 pid=create_account(db,'fighter',Path('/tmp/test/admin').read_text().strip())
 db.execute('INSERT INTO game.players(id,channel,data) VALUES (%s,%s,%s)',(pid,'meadow',Jsonb(dict(mode='FIELD',name='fighter',achievementSeasonId='first',version=0,coins=0,hp=55,attributes=dict(body=10),fp=10,fpUpdatedAt=time.time(),fpLoginDate=None,position=dict(column=5,row=3)))))
 create_account(db,'newcomer',Path('/tmp/test/admin').read_text().strip())
 create_account(db,'visitor',Path('/tmp/test/admin').read_text().strip())
PY
compose up -d --no-build api
export PORT=$(compose port api 18080|cut -d: -f2)
wait_status 503
cat >"$d/test.py" <<'PY'
import urllib.request as http,os,json,uuid,sys,time
headers={'Content-Type':'application/json'}
def call(path,body=None):
 r=http.Request('http://127.0.0.1:'+os.environ['PORT']+('/'+path if path.startswith('v2/') else '/v1/'+path),None if body is None else json.dumps(body).encode(),headers)
 with http.urlopen(r,timeout=5) as resp:return json.load(resp)
headers['Authorization']='Bearer '+call('auth/community/login',dict(login_name='newcomer',password=open(os.environ['DB_PASSWORD_FILE']).read().strip()))['access_token']
if sys.argv[1]=='play':
 call('v2/players/me',dict(requestId=str(uuid.uuid4()),expectedVersion=0,nickname='sample'))
 call('world/enter',dict(requestId=str(uuid.uuid4()),expectedVersion=1))
 moved=call('game/moves',dict(requestId=str(uuid.uuid4()),expectedVersion=2,position=dict(column=15,row=17)))
 assert moved['state']['me']['position']==dict(column=15,row=17)
state=call('game/state')
me=state['me']
assert state['map']['id']==me['lastMapId'] and state['map']['name'] and state['serverTime']>0
assert state['messages']==[] and me['cp']==me['cpGeneral']+me['cpSeasonal']
assert me['mode']=='FIELD' and me['position']==dict(column=15,row=17) and me['version']==3
assert len(call('v2/maps/world')['maps']) == 30
assert call('v2/players/me/hunts')['entries'] == []
print('New player world entry and movement OK')
headers['Authorization']='Bearer '+call('auth/community/login',dict(login_name='walker',password=open(os.environ['DB_PASSWORD_FILE']).read().strip()))['access_token']
if sys.argv[1]=='play':
 assert call('game/moves',dict(requestId=str(uuid.uuid4()),expectedVersion=0,position=dict(column=1,row=0)))['cursor']==1
state=call('game/state')
assert state['me']['position']==dict(column=1,row=0) and state['cursor']==(1 if sys.argv[1]=='play' else 2)
if sys.argv[1]!='play': assert state['version']>0
print('Field OK',state['version'],state['me']['fp'])
shop='game/workshops/community/'
if sys.argv[1]=='play':
 q=call(shop+'refining-quote?collectionId=hide&grade=low&quantity=4')
 cmd=dict(requestId=str(uuid.uuid4()),expectedVersion=q['playerVersion'],collectionId='hide',grade='low',quantity=4,quoteToken=q['quoteToken'])
 receipt=call(shop+'refining-contracts',cmd)
 assert call(shop+'refining-contracts',cmd)==receipt
else:
 contracts=call(shop+'refining-contracts')['contracts']
 assert len(contracts)==1 and contracts[0]['quote']['outputId']=='tanned-leather-low'
 assert call('game/equipment')['bag']['items']==[]
 assert call('game/state')['me']['coins']==96
 print('Workshop contract restart OK')
headers['Authorization']='Bearer '+call('auth/community/login',dict(login_name='traveler',password=open(os.environ['DB_PASSWORD_FILE']).read().strip()))['access_token']
if sys.argv[1]=='play':
 first=call('game/story/opening')['frames'][0]
 with http.urlopen('http://127.0.0.1:'+os.environ['PORT']+first['url']) as resp: assert resp.read(4)==b'RIFF'
 call('game/story/prologue',dict(requestId=str(uuid.uuid4()),expectedVersion=0,action='SHOWN'))
 guard='game/guard-centers/gate-north-guard-center/traveler-permit-'
 q=call(guard+'quote')
 call(guard+'purchases',dict(requestId=str(uuid.uuid4()),expectedVersion=1,policyVersion=q['policyVersion'],priceP=q['priceP'],quotedExpiresAt=q['expiresAt']))
 call('maps/transitions',dict(requestId=str(uuid.uuid4()),expectedVersion=2,connectionId='gate-north'))
else:
 town=call('game/state')
 assert town['me']['storyPrologue']['stepId']=='dew' and town['channel']['id']=='iseulon'
 assert call('maps/current')['safeTown']
 call('game/moves',dict(requestId=str(uuid.uuid4()),expectedVersion=3,position=dict(column=14,row=28)))
 assert call('game/state')['me']['fp']==10
 print('Story + illustration + travel + town restart OK')
headers['Authorization']='Bearer '+call('auth/community/login',dict(login_name='fighter',password=open(os.environ['DB_PASSWORD_FILE']).read().strip()))['access_token']
if sys.argv[1]=='play':
 call('game/encounters/reserve',dict(requestId=str(uuid.uuid4()),expectedVersion=0,monsterId='meadow-passive'))
battle=call('game/state')['battle']
assert battle['status']=='ACTIVE' and len(battle['units'])==3
assert 'damageRandom' not in battle
if sys.argv[1]!='play':
 for kind in ['GUARD','SURRENDER']:
  action=dict(type=kind,turnId=battle['turnId'],battleId=battle['id'])
  cmd=dict(requestId=str(uuid.uuid4()),expectedVersion=battle['version'],action=action)
  result=call('game/battle/commands',cmd)
  assert result==call('game/battle/commands',cmd)
  battle=call('game/state')['battle']
 assert not battle and call('game/state')['lastResult']['result']=='SURRENDER'
 print('Battle restart + settlement OK')
token=call('auth/community/login',dict(login_name='visitor',password=open(os.environ['DB_PASSWORD_FILE']).read().strip()))['access_token']
headers['Authorization']='Bearer '+token
w=call('community/world')
if sys.argv[1]=='play':
 assert w['revision']==0
 call('community/move',dict(column=1,row=0,revision=0))
 call('community/attack',dict(revision=1))
 call('community/explorations',dict(requestId=str(uuid.uuid4()),revision=2))
 assert call('community/world')['pendingExploration']
else:
 assert w['position']==dict(column=1,row=0) and w['encounter']['remaining']==7 and w['coins']==17 and w['revision']==3 and not w['pendingExploration'],w
 print('PostgreSQL restart OK',w['coins'],w['revision'])
PY
test "$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:$PORT/readyz")" = 503
python3 "$d/test.py" play
compose restart api
compose up -d --no-build worker
export PORT=$(compose port api 18080|cut -d: -f2)
wait_status 200
python3 "$d/test.py" verify
curl --fail -s "http://127.0.0.1:$PORT/readyz"
compose stop worker
wait_status 503
test "$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:$PORT/readyz")" = 503
echo ' stale heartbeat OK'
