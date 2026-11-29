"""Actorless pool analyses through the existing private VM Hunter observer."""
from uuid import uuid4
from app.identity.service import query
from app.telephony.pool.config import installed

def budget(db,account):
    if not installed(db):return dict(active=0,recent=0,unresolved=0,used=0)
    return dict(query(db,'''SELECT
        (SELECT count(*) FROM staging.pool_analyses WHERE account_sid=:account AND result_at IS NULL AND created_at>statement_timestamp()-interval '20 seconds') AS active,
        (SELECT count(*) FROM staging.pool_analyses WHERE account_sid=:account AND created_at>statement_timestamp()-interval '1 second') AS recent,
        (SELECT count(*) FROM (SELECT 1 FROM staging.pool_analyses WHERE account_sid=:account AND NOT stop_confirmed AND cleanup_verified_at IS NULL
            AND (result_at IS NOT NULL OR created_at<statement_timestamp()-interval '20 seconds') LIMIT 1) unresolved) AS unresolved,
        (SELECT count(*) FROM (SELECT 1 FROM staging.pool_analyses WHERE account_sid=:account LIMIT 1000) used) AS used''',account=account).mappings().one())

class Composite:
    def __init__(self,legacy):
        self.legacy=legacy
        self.engine,self.profile,self.pilot=legacy.engine,legacy.profile,legacy.pilot
        self.provider_quota=legacy.provider_quota

    def is_pool(self,payload):
        with self.engine.connect() as db:
            return installed(db) and bool(query(db,'SELECT 1 FROM staging.pool_attempts WHERE id=CAST(:id AS uuid)',id=payload['intent_id']).first())

    def claim(self,payload):
        if not self.is_pool(payload):return self.legacy.claim(payload)
        from app.telephony.vmhunter_observer import parse_payload,CLEANUP_LOOKUP_SQL
        from app.telephony.pool import config
        identifier,call,pilot=parse_payload(payload)
        if (not config.enabled() or pilot!=self.pilot.identifier or not self.pilot.enabled
                or self.pilot.mode!='screen' or not self.pilot.screening_approved or self.pilot.scope!='campaign'):
            return None
        with self.engine.begin() as db:
            query(db,"SET LOCAL lock_timeout='250ms'")
            query(db,"SET LOCAL statement_timeout='1500ms'")
            query(db,'SELECT pg_advisory_xact_lock(hashtextextended(:key,78213))',key='vmhunter/'+self.profile.account_sid)
            row=query(db,'''SELECT p.* FROM staging.pool_attempts p JOIN staging.campaigns c ON c.id=p.campaign_id AND c.is_active
                JOIN staging.campaign_contacts cc ON cc.campaign_id=p.campaign_id AND cc.contact_id=p.contact_id AND cc.is_active
                JOIN staging.contacts ct ON ct.id=p.contact_id AND ct.phone=p.destination
                WHERE p.id=:id AND p.account_sid=:account AND p.call_sid=:call''',id=identifier,account=self.profile.account_sid,call=call).mappings().first()
            if (not row or row['state']!='screening' or row['snapshot'].get('decision') is not None
                    or row['campaign_id'] not in self.pilot.campaigns
                    or query(db,'SELECT 1 FROM staging.pool_analyses WHERE attempt_id=:id',id=identifier).first()):return None
            allowed=config.agent_ids()
            if allowed is not None:
                from uuid import UUID
                if UUID(row['context']['planned_by']) not in allowed:return None
            from app.telephony.service import profile_hash
            if row['context'].get('profile_hash')!=profile_hash(self.profile):return None
            own=budget(db,self.profile.account_sid)
            if own['unresolved'] or query(db,CLEANUP_LOOKUP_SQL+' LIMIT 1',account=self.profile.account_sid,include_recent=False).first():return None
            active=query(db,'''SELECT count(*)
                FROM staging.voice_events c JOIN staging.voice_intents i ON i.id=c.intent_id
                WHERE i.account_sid=:account AND c.kind='vmhunter.claim'
                AND i.created_at>statement_timestamp()-interval '35 minutes' AND c.created_at>statement_timestamp()-interval '20 seconds'
                AND NOT EXISTS(SELECT 1 FROM staging.voice_events r WHERE r.intent_id=c.intent_id AND r.kind='vmhunter.result')''',account=self.profile.account_sid).scalar_one()
            recent=query(db,'''SELECT count(*) FROM (SELECT 1 FROM staging.voice_events c JOIN staging.voice_intents i ON i.id=c.intent_id
                WHERE i.account_sid=:account AND c.kind='vmhunter.claim' AND c.created_at>statement_timestamp()-interval '1 second' LIMIT 5) recent''',account=self.profile.account_sid).scalar_one()
            used=0
            if self.provider_quota is None:
                used=query(db,'''SELECT count(*) FROM (SELECT 1 FROM staging.voice_events c JOIN staging.voice_intents i ON i.id=c.intent_id
                    WHERE i.account_sid=:account AND c.kind='vmhunter.claim' AND c.details->>'pilot_id'=:pilot LIMIT :budget) used''',
                    account=self.profile.account_sid,pilot=str(pilot),budget=self.pilot.max_analyses).scalar_one()
            capacity=self.provider_quota.max_concurrent if self.provider_quota else 2
            cps=self.provider_quota.calls_per_second if self.provider_quota else None
            if own['active']+active>=capacity or (cps and own['recent']+recent>=cps):return None
            if self.provider_quota is None and own['used']+used>=self.pilot.max_analyses:return None
            nonce=uuid4().hex
            query(db,'''INSERT INTO staging.pool_analyses(attempt_id,account_sid,call_sid,pilot_id,nonce)
                VALUES (:id,:account,:call,:pilot,:nonce)''',id=identifier,account=self.profile.account_sid,call=call,pilot=pilot,nonce=nonce)
            return dict(payload,nonce=nonce)

    def result(self,payload,result,*,stop_confirmed,audio_stats=None):
        if not self.is_pool(payload):return self.legacy.result(payload,result,stop_confirmed=stop_confirmed,audio_stats=audio_stats)
        from app.telephony.vmhunter_observer import parse_payload
        from app.telephony import vmhunter as vm
        import json
        identifier,call,pilot=parse_payload(payload,nonce=True)
        if type(stop_confirmed) is not bool:raise ValueError('Invalid cleanup proof')
        if audio_stats is not None and (not isinstance(audio_stats,dict) or set(audio_stats)!={'pcm_bytes','frames','signal_frames'}
                or any(type(v) is not int for v in audio_stats.values())
                or not 0<=audio_stats['signal_frames']<=audio_stats['frames']<=vm.MAX_AUDIO_BYTES//160
                or audio_stats['pcm_bytes']!=audio_stats['frames']*320):raise ValueError('Invalid audio counters')
        with self.engine.begin() as db:
            query(db,'''UPDATE staging.pool_analyses SET status=:status,cause=:cause,stop_confirmed=:stop,
                audio_stats=CAST(:stats AS jsonb),result_at=clock_timestamp() WHERE attempt_id=:id AND account_sid=:account
                AND call_sid=:call AND pilot_id=:pilot AND nonce=:nonce AND result_at IS NULL''',id=identifier,
                account=self.profile.account_sid,call=call,pilot=pilot,nonce=payload['nonce'],status=result.status,
                cause=result.cause,stop=stop_confirmed,stats=json.dumps(audio_stats))

    def cleanup_candidates(self,*,include_recent=False):
        legacy=self.legacy.cleanup_candidates(include_recent=include_recent)
        with self.engine.connect() as db:
            if not installed(db):return legacy
            rows=query(db,'''SELECT attempt_id,call_sid,pilot_id,nonce FROM staging.pool_analyses
                WHERE account_sid=:account AND NOT stop_confirmed AND cleanup_verified_at IS NULL
                AND (:recent OR result_at IS NOT NULL OR created_at<statement_timestamp()-interval '20 seconds')
                ORDER BY created_at LIMIT 10''',account=self.profile.account_sid,recent=include_recent).mappings().all()
            return legacy+[dict(intent_id=str(r['attempt_id']),call_sid=r['call_sid'],pilot_id=str(r['pilot_id']),nonce=r['nonce']) for r in rows]

    def verify_cleanup(self,payload,status):
        if not self.is_pool(payload):return self.legacy.verify_cleanup(payload,status)
        from app.telephony.vmhunter_observer import parse_payload,TERMINAL_PROVIDER_STATES
        identifier,call,pilot=parse_payload(payload,nonce=True)
        if status not in TERMINAL_PROVIDER_STATES:return False
        with self.engine.begin() as db:
            return query(db,'''UPDATE staging.pool_analyses a SET cleanup_verified_at=clock_timestamp()
                FROM staging.pool_attempts p WHERE p.id=a.attempt_id AND p.id=:id AND a.account_sid=:account
                AND a.call_sid=:call AND p.call_sid=:call AND a.pilot_id=:pilot AND a.nonce=:nonce
                AND (p.state='finished' OR p.snapshot->>'parent_terminal' IS NOT NULL) RETURNING a.attempt_id''',
                id=identifier,account=self.profile.account_sid,call=call,pilot=pilot,nonce=payload['nonce']).first() is not None
