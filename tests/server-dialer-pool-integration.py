"""Executed proof on disposable PostgreSQL; no external provider adapter."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone, timedelta
import json
import os
import queue
import subprocess
import tempfile
import shutil
import time
import urllib.request
import urllib.error
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy.exc import DBAPIError, IntegrityError
from app.database import make_engine
from app.identity.service import query
from app.telephony.pool import core as p, ledger

assert os.environ['DB_HOST'] == 'db' and os.environ['COMMUNICATIONS_MODE'] == 'disabled'
subprocess.run(['alembic','upgrade','head'],check=True)
engine = make_engine()
def business_snapshot():
    with engine.connect() as db:
        return {name: tuple(query(db, 'SELECT count(*),coalesce(sum(hashtextextended(row_to_json(t)::text,0)),0) FROM staging.'+name+' t').one())
                for name in ('voice_intents','voice_events','identity_users','contacts','campaigns')}
before = business_snapshot()
subprocess.run(['alembic','-c','pool-alembic.ini','upgrade','p0002_pool_runtime'],check=True)
subprocess.run(['alembic','-c','pool-alembic.ini','upgrade','p0002_pool_runtime'],check=True)
assert business_snapshot() == before, 'Additive migration changed legacy business data'
with engine.connect() as db:
    assert query(db,'SELECT version_num FROM staging.alembic_version').scalar_one() == '0012_incoming_runtime'
    assert query(db,'SELECT version_num FROM staging.pool_alembic_version').scalar_one() == 'p0002_pool_runtime'

owner, campaign = uuid4(), uuid4()
with engine.begin() as db:
    query(db,"INSERT INTO staging.identity_users(id,email,display_name,role,password_hash) VALUES (:id,:email,'Pool synthetic','agent','unused')",
          id=owner,email=str(owner)+'@example.invalid')
    query(db,"INSERT INTO staging.campaigns(id,name,timezone,created_by) VALUES (:id,'Pool synthetic','America/Toronto',:owner)",id=campaign,owner=owner)

engine.dispose()
with patch.dict(os.environ, {'DB_USER':'ut_staging_runtime','DB_PASSWORD_FILE':'/run/secrets/runtime_password'}):
    engine=make_engine(pool_size=5)

ACCOUNT='AC'+'a'*32
def new_attempt(index):
    contact=uuid4()
    number='+1416555'+str(1000+index)
    with engine.begin() as db:
        query(db,'INSERT INTO staging.contacts(id,phone) VALUES (:id,:phone)',id=contact,phone=number)
    return p.Attempt(uuid4(),ACCOUNT,campaign,contact,number,'+14165559999',datetime.now(timezone.utc))

def save(effect, expected):
    with engine.begin() as db:
        return ledger.save(db,effect,expected_revision=expected)

def plan(index):
    row=new_attempt(index)
    return save(p.Effect(row),None)

# Concurrent reducers cannot originate twice for one attempt/revision.
row=plan(1)
effect=p.dispatch(row)
def competing_dispatch(_):
    try:save(effect,0);return 'saved'
    except ledger.Conflict:return 'conflict'
with ThreadPoolExecutor(max_workers=20) as pool:
    results=list(pool.map(competing_dispatch,range(20)))
assert results.count('saved') == 1 and results.count('conflict') == 19
with engine.connect() as db:
    assert query(db,"SELECT count(*) FROM staging.pool_commands WHERE action='originate'").scalar_one() == 1

# Actual DB rollback leaves no command nor partial transition.
rolled=plan(2)
try:
    with engine.begin() as db:
        ledger.save(db,p.dispatch(rolled),expected_revision=0)
        raise RuntimeError('synthetic rollback')
except RuntimeError:pass
with engine.connect() as db:
    assert ledger.read(db,rolled.id).revision == 0
    assert query(db,'SELECT count(*) FROM staging.pool_commands WHERE attempt_id=:id',id=rolled.id).scalar_one() == 0

# Per-destination uniqueness remains enforced even across different attempt IDs.
duplicate=replace(rolled,id=uuid4())
try:save(p.Effect(duplicate),None)
except IntegrityError:pass
else:raise AssertionError('Duplicate active destination was admitted')

# Ambiguous network POST is journalled, never silently rescheduled by restart.
with engine.begin() as db:
    job=ledger.take(db,ACCOUNT,calls_per_second=5)
assert job and job['attempt_id'] == row.id
with engine.begin() as db:
    assert ledger.acknowledge(db,job['id'],certain=False)
    assert not ledger.acknowledge(db,job['id'],certain=True)
save(p.dispatch_uncertain(effect.attempt),1)
engine.dispose()
with patch.dict(os.environ, {'DB_USER':'ut_staging_runtime','DB_PASSWORD_FILE':'/run/secrets/runtime_password'}):
    engine=make_engine(pool_size=5)
with engine.connect() as db:
    recovered=ledger.read(db,row.id)
    assert recovered.state == p.State.UNCERTAIN and recovered.active
    assert p.dispatch(recovered).action == p.Action.RECONCILE
    assert query(db,"SELECT state FROM staging.pool_commands WHERE id=:id",id=job['id']).scalar_one() == 'uncertain'
with engine.begin() as db:
    reconcile=ledger.take(db,ACCOUNT,calls_per_second=5)
    assert reconcile['action'] == 'reconcile'
    ledger.acknowledge(db,reconcile['id'],certain=True)

# Unknown CallSid recovered through a bound terminal observation; stale writes fail.
finished=p.parent_status(recovered,account_sid=ACCOUNT,call_sid='CA'+uuid4().hex,status='failed',sequence=1,now=datetime.now(timezone.utc))
save(finished,recovered.revision)
with engine.connect() as db:
    assert not ledger.read(db,row.id).active

# Durable rolling-second admission across genuinely concurrent transactions.
rows=[plan(i) for i in range(3,9)]
for value in rows:save(p.dispatch(value),0)
# A cleanup/hangup command must not wait behind the originate CPS budget.
urgent=plan(20)
urgent=save(p.dispatch(urgent),urgent.revision)
urgent_now=datetime.now(timezone.utc)
urgent=save(p.parent_status(urgent,account_sid=ACCOUNT,call_sid='CA'+uuid4().hex,
    status='in-progress',sequence=0,now=urgent_now),urgent.revision)
urgent=save(p.classify(urgent,verdict='MACHINE',reason='MACHINE',stop_confirmed=True,
    now=urgent_now,policy=p.Policy()),urgent.revision)
# Its already superseded originate/screen commands are obsolete and must not be
# returned as executable work. Priority should reach the urgent end_call first.
with engine.begin() as db:
    urgent_job=ledger.take(db,ACCOUNT,calls_per_second=5)
    assert urgent_job and urgent_job['action']=='end_call', 'Hangup queued behind new calls'
    ledger.acknowledge(db,urgent_job['id'],certain=True)
time.sleep(1.05)
def take(_):
    with engine.begin() as db:return ledger.take(db,ACCOUNT,calls_per_second=5)
with ThreadPoolExecutor(max_workers=6) as pool:
    jobs=list(pool.map(take,range(6)))
assert sum(job is not None for job in jobs) == 5, 'Global rolling originating rate was not enforced'
engine.dispose()
with patch.dict(os.environ, {'DB_USER':'ut_staging_runtime','DB_PASSWORD_FILE':'/run/secrets/runtime_password'}):
    engine=make_engine(pool_size=5)
with engine.begin() as db:
    assert ledger.take(db,ACCOUNT,calls_per_second=5) is None, 'Restart reset rate admission'

# Account advisory lock matches manual/incoming admission (not just in-process locks).
from sqlalchemy.exc import OperationalError
with engine.begin() as blocker:
    ledger.lock_account(blocker,ACCOUNT)
    def blocked_account():
        try:
            with engine.begin() as db:
                query(db,"SET LOCAL lock_timeout='150ms'")
                ledger.lock_account(db,ACCOUNT)
        except OperationalError as error:
            assert error.orig.sqlstate == '55P03'
            return True
        return False
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(blocked_account).result(timeout=5)

# An offered child without a delivered SID still prevents double agent assignment.
def offer(value,actor_id=owner):
    now=datetime.now(timezone.utc)
    value=save(p.dispatch(value),value.revision)
    value=save(p.parent_status(value,account_sid=ACCOUNT,call_sid='CA'+uuid4().hex,
        status='in-progress',sequence=0,now=now),value.revision)
    value=save(p.classify(value,verdict='HUMAN',reason='HUMAN',stop_confirmed=True,now=now,policy=p.Policy()),value.revision)
    a=p.Agent(actor_id,uuid4(),frozenset({campaign}),now+timedelta(seconds=30),now)
    return p.assign(value,a,uuid4(),now)
first=plan(10);second=plan(11)
first_effect=offer(first)
save(first_effect,first_effect.attempt.revision-1)
try:
    save(p.Effect(replace(first_effect.attempt,actor_id=uuid4(),revision=first_effect.attempt.revision+1)),first_effect.attempt.revision)
except ledger.Conflict:pass
else:raise AssertionError('An assigned call was rebound to another actor')
second_effect=offer(second)
try:save(second_effect,second_effect.attempt.revision-1)
except IntegrityError:pass
else:raise AssertionError('Actor was assigned two active pool calls')
with engine.connect() as db:
    assert ledger.decode(json.loads(ledger.encode(first_effect.attempt))) == first_effect.attempt

# Reproduce the actual legacy lock order: authenticate locks actor first, then
# manual/incoming admission locks the account. Pool FK checks must not invert it.
lock_actor=uuid4()
with engine.begin() as db:
    query(db,"INSERT INTO staging.identity_users(id,email,display_name,role,password_hash) VALUES (:id,:email,'Lock synthetic','agent','unused')",
          id=lock_actor,email=str(lock_actor)+'@example.invalid')
lock_effect=offer(plan(12),lock_actor)
pid_queue=queue.Queue()
def assign_while_legacy_actor_locked():
    with engine.begin() as db:
        pid_queue.put(query(db,'SELECT pg_backend_pid()').scalar_one())
        return ledger.save(db,lock_effect,expected_revision=lock_effect.attempt.revision-1)
with ThreadPoolExecutor(max_workers=1) as pool:
    blocked=None
    try:
        with engine.begin() as legacy:
            query(legacy,'SELECT id FROM staging.identity_users WHERE id=:id FOR UPDATE',id=lock_actor)
            future=pool.submit(assign_while_legacy_actor_locked)
            pid=pid_queue.get(timeout=5)
            for _ in range(100):
                with engine.connect() as observer:
                    waiting=query(observer,"SELECT wait_event_type='Lock' FROM pg_stat_activity WHERE pid=:pid",pid=pid).scalar_one()
                if waiting:break
                time.sleep(.02)
            else:raise AssertionError('Pool actor-lock contention fixture did not reach its barrier')
            query(legacy,"SET LOCAL lock_timeout='200ms'")
            ledger.lock_account(legacy,ACCOUNT)
    except OperationalError as error:
        blocked=error.orig.sqlstate
    finally:
        future.result(timeout=10)
    assert blocked is None, 'Pool/legacy lock-order inversion blocked the existing caller: '+str(blocked)

# A CRM restriction/manual reservation can similarly hold the contact before
# account admission. Plan insertion must acquire its FK lock in that order.
contact_plan=new_attempt(13)
def plan_while_contact_locked():
    with engine.begin() as db:
        pid_queue.put(query(db,'SELECT pg_backend_pid()').scalar_one())
        return ledger.save(db,p.Effect(contact_plan),expected_revision=None)
with ThreadPoolExecutor(max_workers=1) as pool:
    blocked=None
    try:
        with engine.begin() as legacy:
            query(legacy,'SELECT id FROM staging.contacts WHERE id=:id FOR UPDATE',id=contact_plan.contact_id)
            future=pool.submit(plan_while_contact_locked)
            pid=pid_queue.get(timeout=5)
            for _ in range(100):
                with engine.connect() as observer:
                    waiting=query(observer,"SELECT wait_event_type='Lock' FROM pg_stat_activity WHERE pid=:pid",pid=pid).scalar_one()
                if waiting:break
                time.sleep(.02)
            else:raise AssertionError('Pool contact-lock fixture did not reach its barrier')
            query(legacy,"SET LOCAL lock_timeout='200ms'")
            ledger.lock_account(legacy,ACCOUNT)
    except OperationalError as error:
        blocked=error.orig.sqlstate
    finally:
        future.result(timeout=10)
    assert blocked is None, 'Pool/CRM contact lock-order inversion: '+str(blocked)

# Runtime cannot tamper with the immutable journal, migration markers, or schema.
for sql in ("UPDATE staging.pool_events SET state='finished'", 'DELETE FROM staging.pool_attempts',
            "UPDATE staging.pool_alembic_version SET version_num='forged'", 'CREATE TABLE staging.pool_forbidden(id integer)'):
    try:
        with engine.begin() as db:query(db,sql)
    except DBAPIError as error:
        assert error.orig.sqlstate == '42501'
    else:raise AssertionError('Runtime unexpectedly allowed protected operation')

# Rollback means preserve history, not destructive downgrade. Run actual Alembic
# downgrade and require refusal plus unchanged data/version markers.
def pool_history_snapshot():
    with engine.connect() as db:
        return {name:tuple(query(db,'SELECT count(*),coalesce(sum(hashtextextended(row_to_json(t)::text,0)),0) FROM staging.'+name+' t').one())
                for name in ('pool_attempts','pool_events','pool_commands')}
before_expand=(business_snapshot(),pool_history_snapshot())
subprocess.run(['alembic','-c','pool-alembic.ini','upgrade','head'],check=True)
subprocess.run(['alembic','-c','pool-alembic.ini','upgrade','head'],check=True)
assert (business_snapshot(),pool_history_snapshot())==before_expand,'Pacing expansion changed existing business/call evidence'
with engine.connect() as db:
    assert query(db,"SELECT to_regclass('staging.pool_campaign_recent') IS NOT NULL").scalar_one()
    assert query(db,'SELECT version_num FROM staging.pool_alembic_version').scalar_one()=='p0003_pool_pacing'
try:
    with engine.begin() as db:query(db,'DELETE FROM staging.pool_pacing')
except DBAPIError as error:assert error.orig.sqlstate=='42501'
else:raise AssertionError('Runtime can delete pacing evidence')
with engine.connect() as db:
    before_rollback=tuple(query(db,'SELECT count(*),sum(revision) FROM staging.pool_attempts').one())
result=subprocess.run(['alembic','-c','pool-alembic.ini','downgrade','base'],capture_output=True,text=True)
assert result.returncode != 0 and 'Preserve pacing and call evidence' in result.stderr
with engine.connect() as db:
    assert tuple(query(db,'SELECT count(*),sum(revision) FROM staging.pool_attempts').one()) == before_rollback
    assert query(db,'SELECT version_num FROM staging.pool_alembic_version').scalar_one() == 'p0003_pool_pacing'
    assert query(db,'SELECT version_num FROM staging.alembic_version').scalar_one() == '0012_incoming_runtime'

# Real HTTP API compatibility against the expanded disposable schema. This is
# the frozen e666b02 preceding application source, not today's implementation.
previous='/tmp/preceding-pool'
shutil.copytree('/previous/app',previous+'/app',ignore=shutil.ignore_patterns('__pycache__'))
shutil.copytree('/app/web',previous+'/web')
api_env=os.environ|{'DB_USER':'ut_staging_runtime','DB_PASSWORD_FILE':'/run/secrets/runtime_password','PYTHONPATH':previous}
loaded=subprocess.check_output(['python','-c','import app.telephony.pool.runtime as m;print(m.__file__)'],
    env=api_env,cwd='/tmp',text=True).strip()
assert loaded==previous+'/app/telephony/pool/runtime.py',loaded
with tempfile.TemporaryFile(mode='w+t') as api_log:
    process=subprocess.Popen(['uvicorn','app.main:app','--app-dir',previous,'--host','127.0.0.1','--port','8110',
                              '--no-access-log','--no-proxy-headers'],env=api_env,
                             stdout=api_log,stderr=subprocess.STDOUT)
    try:
        for _ in range(100):
            if process.poll() is not None:raise AssertionError('Isolated API exited before readiness')
            try:
                with urllib.request.urlopen('http://127.0.0.1:8110/health/ready',timeout=1) as response:
                    health=json.load(response)
                break
            except (urllib.error.URLError,TimeoutError):time.sleep(.05)
        else:raise AssertionError('Isolated API readiness timed out')
        assert health['status']=='ready' and health['migration']=='0012_incoming_runtime'
        assert not health['calling_enabled']
        for path,expected in [('/api/telephony/test/session',401),('/api/telephony/pool/session',401)]:
            try:urllib.request.urlopen('http://127.0.0.1:8110'+path,timeout=3)
            except urllib.error.HTTPError as error:assert error.code==expected
            else:raise AssertionError('Unexpected unauthenticated or pool route exposure')
    except BaseException:
        api_log.flush()
        api_log.seek(0)
        print('Isolated synthetic API diagnostic:\n'+api_log.read()[-6000:],flush=True)
        raise
    finally:
        process.terminate()
        process.wait(timeout=10)
print(json.dumps(dict(status='PASS',database='disposable PostgreSQL 18',external_calls=0,
    concurrent_reducers=20,winning_originate=1,stale_reducers_rejected=19,
    transaction_rollback_preserves_outbox=True,duplicate_destination_denied=True,
    ambiguous_post_not_retried=True,restart_preserves_uncertainty=True,
    concurrent_originating_limit=5,rate_survives_restart=True,shared_account_lock=True,
    hangup_priority_over_origination=True,
    duplicate_agent_denied=True,runtime_ddl_and_journal_writes_denied=True,
    assigned_actor_cannot_be_rebound=True,
    legacy_actor_account_lock_order_preserved=True,
    legacy_contact_account_lock_order_preserved=True,
    real_http_legacy_api_ready_with_pool_schema=True,unauthenticated_voice_denied=True,
    new_pool_routes_not_exposed=True,
    destructive_downgrade_refused=True,legacy_marker='0012_incoming_runtime')))
engine.dispose()
