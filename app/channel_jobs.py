"""채널 주기 작업의 영속 소유권과 늦은 실행을 차단하는 토큰."""
from dataclasses import dataclass
from uuid import uuid4
from app.db import worker_channel_transaction

RUNNING = "RUNNING"
READY = "READY"
LEASE_SECONDS = 30
WORKER_ID = str(uuid4())


class LeaseLost(RuntimeError):
    """만료되거나 다른 실행자가 인계받은 작업이다."""


@dataclass(frozen=True)
class Job:
    channel: str
    owner: str
    token: int
    version: int


def database_time(c):
    return c.execute('SELECT EXTRACT(EPOCH FROM clock_timestamp())::double precision AS now').fetchone()['now']


def claim(channel, owner=WORKER_ID, *, worker_database_session=None):
    with worker_channel_transaction(worker_database_session) as c:
        # 실행·완료와 동일하게 채널 → 작업 순으로 잠근다.
        row = c.execute('SELECT data FROM game.channels WHERE id=%s FOR UPDATE SKIP LOCKED', (channel,)).fetchone()
        if row is None:
            return None
        c.execute('INSERT INTO game.channel_jobs(channel) VALUES (%s) ON CONFLICT DO NOTHING', (channel,))
        now = database_time(c)
        job = c.execute('''UPDATE game.channel_jobs SET owner=%s,token=token+1,
            expected_version=%s,lease_expires_at=%s,status=%s
            WHERE channel=%s AND due_at<=%s AND (status=%s OR lease_expires_at<=%s)
            RETURNING token''', (owner, row['data']['version'], now + LEASE_SECONDS, RUNNING, channel, now, READY, now)).fetchone()
        if job is None:
            return None
        return Job(channel,owner,job['token'],row['data']['version'])


def validate(c, job):
    row = c.execute('SELECT * FROM game.channel_jobs WHERE channel=%s FOR UPDATE', (job.channel,)).fetchone()
    if (row is None or row['status'] != RUNNING or row['owner']!=job.owner
            or row['token']!=job.token or row['expected_version']!=job.version
            or row['lease_expires_at']<=database_time(c)):
        raise LeaseLost(f'채널 작업 소유권이 만료되거나 변경되었습니다: {job.channel}/{job.token}')


def complete(c, job):
    validate(c,job)
    c.execute("""UPDATE game.channel_jobs SET status=%s,completed_at=%s,due_at=%s
        WHERE channel=%s AND owner=%s AND token=%s""",
        (READY, database_time(c), database_time(c), job.channel, job.owner, job.token))


def release(c, job):
    # 채널이 사용 중이면 실행하지 않은 선점만 반환한다. 새 소유자는 건드리지 않는다.
    c.execute("""UPDATE game.channel_jobs SET status=%s,lease_expires_at=0
        WHERE channel=%s AND owner=%s AND token=%s AND status=%s""",
        (READY, job.channel, job.owner, job.token, RUNNING))
