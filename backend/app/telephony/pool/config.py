"""Capability checks: no implicit activation on an existing deployment."""
import os
import logging
import time
from uuid import UUID
from app.identity.service import query

def installed(db):
    return bool(query(db,"SELECT to_regclass('staging.pool_agents') IS NOT NULL").scalar_one())

def enabled():
    return os.environ.get('SERVER_DIALER_ENABLED')=='1'

def operational(db):
    revision=os.environ.get('APP_REVISION','development')
    if revision=='development':return True  # isolated fixtures; production deployer requires a full SHA
    return bool(query(db,'''SELECT 1 FROM staging.pool_runtime WHERE singleton
        AND worker_revision=:revision AND observer_revision=:revision
        AND heartbeat_at>clock_timestamp()-interval '30 seconds' ''',revision=revision).first())

def agent_ids():
    value=os.environ.get('SERVER_DIALER_AGENT_IDS','')
    if value=='all':return None
    if not value:return frozenset()
    return frozenset(UUID(part) for part in value.split(','))

_last_policy_warning=0.0
def policy():
    global _last_policy_warning
    from app.telephony.vmhunter_observer import policy_from_file
    path=os.environ.get('VMHUNTER_PILOT_FILE')
    if not path:return None
    try:value=policy_from_file(path)
    except Exception as error:
        if time.monotonic()-_last_policy_warning>60:
            logging.getLogger(__name__).warning('pool_policy_unavailable type=%s',type(error).__name__)
            _last_policy_warning=time.monotonic()
        return None  # optional filtering must not break ordinary campaign/reception APIs
    return value if value.enabled and value.mode=='screen' and value.screening_approved and value.scope=='campaign' else None

def campaigns():
    value=policy()
    return value.campaigns if value else frozenset()

def occupancy(db,account,actor=None):
    if not installed(db):return {'total':0,'actor_busy':False}
    return query(db,'''SELECT count(*) FILTER(WHERE account_sid=:account AND intent_id IS NULL) AS total,
        coalesce(bool_or(actor_id=CAST(:actor AS uuid)),false) AS actor_busy
        FROM staging.pool_attempts WHERE state<>'finished' ''',account=account,actor=actor).mappings().one()

def pause(db,actor):
    if installed(db):
        query(db,"UPDATE staging.pool_agents SET mode='paused',generation=generation+1,updated_at=clock_timestamp() WHERE actor_id=:id AND mode='ready'",id=actor)

def owns(db,identifier):
    return installed(db) and bool(query(db,'SELECT 1 FROM staging.pool_attempts WHERE id=:id',id=identifier).first())
