"""One bounded server scheduler, with network I/O outside PG transactions."""
import asyncio
from dataclasses import replace
import logging
import os
import signal
import threading
from pathlib import Path
from uuid import UUID
import aiohttp
from app.database import make_engine
from app.identity.service import query
from app.telephony.configuration import load_profile
from app.telephony.pool import config,core,ledger,runtime,pacing
from app.telephony.pool.provider import Calls,Refused,NotSent,Uncertain
from app.telephony import vmhunter as vm
from app.telephony.vmhunter_observer import RPC_URL

log=logging.getLogger(__name__)

class Worker:
    def __init__(self,engine,profile,calls,session):
        self.engine,self.profile,self.calls,self.session=engine,profile,calls,session
        self.tasks=set()
        self.last_recovery=0
        self.backoff_until=0
        self.recovery_tasks={}
        self.last_probe=0
        self.observer_revision='unavailable'
        self._db_lock=threading.Lock()
        self.last_activity=0

    def db(self,fn,*args):
        # The process deliberately owns one PG connection. Queue its thread
        # jobs before checkout rather than timing healthy work out behind a
        # query that is already using that one connection.
        with self._db_lock:
            with self.engine.begin() as db:return fn(db,*args)

    def completed(self,task):
        self.tasks.discard(task)
        if not task.cancelled():
            error=task.exception()
            if error:log.error('pool_task_failed type=%s',type(error).__name__)

    async def execute(self,job):
        identifier=job['attempt_id'];action=job['action'];certain=False
        try:
            row=await asyncio.to_thread(self.db,ledger.read,identifier)
            if not row.active:return
            if action=='originate':
                try:
                    allowed=await asyncio.to_thread(self.db,runtime.before_send,self.profile,identifier)
                except Exception:allowed=False
                if not allowed:
                    await asyncio.to_thread(self.db,runtime.reject_before_send,identifier,'policy_or_capacity_changed')
                    certain=True;return
                def ring(db):
                    from app.telephony.dialer_policy import settings
                    return settings(db,row.campaign_id)['policy']['ring_seconds']
                seconds=await asyncio.to_thread(self.db,ring)
                try:
                    value=await self.calls.create(row,seconds)
                except NotSent:
                    self.backoff_until=asyncio.get_running_loop().time()+2
                    await asyncio.to_thread(self.db,runtime.reject_before_send,identifier,'provider_not_connected')
                    certain=True;return
                except Refused as error:
                    self.backoff_until=asyncio.get_running_loop().time()+(30 if error.args and error.args[0] in {'401','403','429'} else 2)
                    await asyncio.to_thread(self.db,runtime.reject_before_send,identifier,'provider_refused')
                    certain=True;return
                def created(db):
                    fresh=runtime.locked(db,identifier)
                    # A signed callback can win the race with the REST response.
                    if not fresh.active:return
                    updated=core.parent_status(fresh,account_sid=self.profile.account_sid,call_sid=value['sid'],
                        status=value['status'],sequence=max(0,fresh.last_sequence),now=runtime.now(db))
                    runtime.save(db,updated,fresh)
                await asyncio.to_thread(self.db,created)
                certain=True
            elif action=='screen':
                pilot=config.policy()
                if pilot and row.state==core.State.SCREENING and row.decision is None:
                    payload=dict(intent_id=str(row.id),call_sid=row.call_sid,pilot_id=str(pilot.identifier))
                    token=vm.ticket(self.profile.shared_key_secret,'dispatch',payload)
                    async with self.session.post(RPC_URL,json={'ticket':token},allow_redirects=False,
                            timeout=aiohttp.ClientTimeout(total=1.25)) as response:
                        if response.status!=202:raise Uncertain('analysis_unavailable')
                        await response.content.read(512)
                certain=True
            elif action=='assign':
                await asyncio.to_thread(self.db,runtime.assign_once,self.profile,identifier)
                certain=True
            elif action=='bridge':
                # The authenticated root TwiML request owns Dial<Client>.
                # No competing REST redirect can interrupt an executing Dial.
                certain=True
            elif action=='end_call':
                await self.calls.end(row)
                certain=True
            elif action=='reconcile':
                await self.recover(row)
                certain=True
        except Exception as error:
            log.warning('pool_command_uncertain action=%s type=%s',action,type(error).__name__)
            if action=='originate':
                self.backoff_until=asyncio.get_running_loop().time()+5
                def ambiguous(db):
                    row=runtime.locked(db,identifier)
                    runtime.save(db,core.dispatch_uncertain(row),row)
                await asyncio.to_thread(self.db,ambiguous)
        finally:
            await asyncio.to_thread(self.db,lambda db:ledger.acknowledge(db,job['id'],certain=certain))

    async def recover(self,row):
        root,children=await self.calls.observe(row)
        if row.state==core.State.ENDING and root['status'] not in core.TERMINAL:
            await self.calls.end(row)  # idempotent resource completion; never a second create
        def apply(db):
            fresh=runtime.locked(db,row.id)
            if not fresh.active:return
            if root['sid']!=fresh.call_sid:return
            for child in children:
                if child['status'] in core.TERMINAL and fresh.assignment_id:
                    fresh=runtime.save(db,core.child_ended(fresh,assignment_id=fresh.assignment_id,
                        child_call_sid=child['sid'],status=child['status'],now=runtime.now(db)),fresh)
            # An empty bounded, complete child listing plus a terminal parent
            # proves a previously authorised but never created agent leg ended.
            if fresh.assignment_id and not children and not fresh.child_call_sid and root['status'] in core.TERMINAL:
                fresh=runtime.save(db,core.change(fresh,child_terminal='canceled'),fresh)
            effect=core.parent_status(fresh,account_sid=self.profile.account_sid,call_sid=fresh.call_sid,
                status=root['status'],sequence=fresh.last_sequence+1,now=runtime.now(db))
            fresh=runtime.save(db,effect,fresh)
            # Parent callback may already have stored terminal evidence before
            # the missing child was recovered; finish with both proofs present.
            if fresh.parent_terminal and fresh.child_terminal and fresh.state!=core.State.FINISHED:
                fresh=runtime.save(db,core.change(fresh,state=core.State.FINISHED,finished_at=runtime.now(db)),fresh)
            runtime.project_state(db,fresh)
            query(db,'UPDATE staging.pool_attempts SET reconciled_at=clock_timestamp() WHERE id=:id',id=row.id)
        await asyncio.to_thread(self.db,apply)

    def advance(self,db):
        identifiers=query(db,"SELECT id FROM staging.pool_attempts WHERE state='screening' ORDER BY created_at LIMIT 20").scalars().all()
        return identifiers

    async def tick(self):
        clock=asyncio.get_running_loop().time()
        if clock-self.last_probe>=5:
            self.last_probe=clock
            try:
                async with self.session.get('http://vmhunter:8080/health/live',timeout=aiohttp.ClientTimeout(total=1),allow_redirects=False) as response:
                    health=await response.json()
                self.observer_revision=health.get('revision','unavailable') if response.status==200 and health.get('pool_protocol')==1 else 'unavailable'
            except Exception:self.observer_revision='unavailable'
        def heartbeat(db):
            query(db,'''INSERT INTO staging.pool_runtime(singleton,worker_revision,observer_revision) VALUES (true,:worker,:observer)
                ON CONFLICT(singleton) DO UPDATE SET worker_revision=excluded.worker_revision,observer_revision=excluded.observer_revision,
                heartbeat_at=clock_timestamp()''',worker=os.environ.get('APP_REVISION','development'),observer=self.observer_revision)
        await asyncio.to_thread(self.db,heartbeat)
        await asyncio.to_thread(self.db,runtime.trim,self.profile)
        def unsettled(db):
            return query(db,"SELECT id FROM staging.pool_attempts WHERE state='finished' AND intent_id IS NULL AND context ? 'planned_by' AND NOT context ? 'settled' ORDER BY created_at LIMIT 20").scalars().all()
        for identifier in await asyncio.to_thread(self.db,unsettled):
            await asyncio.to_thread(self.db,runtime.settle_unassigned,identifier)
        ids=await asyncio.to_thread(self.db,self.advance)
        for identifier in ids:
            row=await asyncio.to_thread(self.db,runtime.decide,identifier)
            if row.decision=='pass':await asyncio.to_thread(self.db,runtime.assign_once,self.profile,identifier)
        ready=await asyncio.to_thread(self.db,config.operational)
        if clock-self.last_activity>=2:
            await asyncio.to_thread(self.db,pacing.refresh,self.profile)
            self.last_activity=clock
        if config.enabled() and ready and asyncio.get_running_loop().time()>=self.backoff_until:
            await asyncio.to_thread(self.db,runtime.plan_once,self.profile)
        while len(self.tasks)<5:
            may_originate=config.enabled() and ready and asyncio.get_running_loop().time()>=self.backoff_until
            job=await asyncio.to_thread(self.db,lambda db:ledger.take(db,self.profile.account_sid,calls_per_second=5,
                allow_originate=may_originate))
            if not job:break
            task=asyncio.create_task(self.execute(job));self.tasks.add(task)
            task.add_done_callback(self.completed)
        if asyncio.get_running_loop().time()-self.last_recovery>=5:
            self.last_recovery=asyncio.get_running_loop().time()
            def pending(db):
                return [ledger.decode(s) for s in query(db,'''SELECT snapshot FROM staging.pool_attempts
                    WHERE account_sid=:account AND state<>'finished' AND call_sid IS NOT NULL
                    AND created_at<clock_timestamp()-interval '5 seconds'
                    AND (reconciled_at IS NULL OR reconciled_at<clock_timestamp()-interval '5 seconds')
                    ORDER BY reconciled_at NULLS FIRST,created_at LIMIT 20''',account=self.profile.account_sid).scalars()]
            for row in await asyncio.to_thread(self.db,pending):
                if len(self.recovery_tasks)>=4:break
                if row.id in self.recovery_tasks:continue
                async def recover_one(value=row):
                    try:await self.recover(value)
                    except Exception as error:log.warning('pool_recovery_waiting type=%s',type(error).__name__)
                    finally:
                        def touched(db):query(db,'UPDATE staging.pool_attempts SET reconciled_at=clock_timestamp() WHERE id=:id',id=value.id)
                        try:await asyncio.to_thread(self.db,touched)
                        finally:self.recovery_tasks.pop(value.id,None)
                self.recovery_tasks[row.id]=asyncio.create_task(recover_one())
        Path('/tmp/pool-heartbeat').touch()

async def main():
    profile=load_profile()
    if profile is None:raise RuntimeError('Calling profile required')
    engine=make_engine(pool_size=1)
    with engine.connect() as db:
        if not config.installed(db):raise RuntimeError('Pool schema must be installed')
    try:
        async with aiohttp.ClientSession(trust_env=False) as session:
            worker=Worker(engine,profile,Calls(profile,session),session)
            stopping=asyncio.Event()
            loop=asyncio.get_running_loop()
            for name in (signal.SIGTERM,signal.SIGINT):loop.add_signal_handler(name,stopping.set)
            try:
                while not stopping.is_set():
                    try:await worker.tick()
                    except Exception as error:
                        log.warning('pool_tick_waiting type=%s',type(error).__name__)
                        await asyncio.sleep(1)
                    try:await asyncio.wait_for(stopping.wait(),timeout=.1)
                    except asyncio.TimeoutError:pass
            finally:
                pending=list(worker.tasks)+list(worker.recovery_tasks.values())
                if pending:
                    done,remaining=await asyncio.wait(pending,timeout=7)
                    for task in remaining:task.cancel()
                    await asyncio.gather(*pending,return_exceptions=True)
    finally:engine.dispose()

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
