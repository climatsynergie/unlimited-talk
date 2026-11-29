"""Shared calling policy for manual, campaign and scheduled callback calls."""
from datetime import datetime,time,timedelta
from zoneinfo import ZoneInfo
import re
from uuid import UUID

import phonenumbers
from fastapi import HTTPException
from pydantic import Field, StrictBool, StrictInt, field_validator, model_validator
from app.identity.service import query
from app.campaigns import service as campaigns
from app.telephony.inbound_settings import Body,Hours,within_hours
from app.telephony.number_health import VERIFICATION_COLUMNS,DIRECTORY_JOIN


class RegionRule(Body):
    number_id: UUID
    country: str = Field(default='',max_length=2)
    prefix: str = Field(default='',max_length=15)

    @model_validator(mode='after')
    def valid_region(self):
        self.country=self.country.upper().strip()
        self.prefix=self.prefix.strip()
        if (not self.country and not self.prefix) or (self.country and self.country not in phonenumbers.SUPPORTED_REGIONS):
            raise ValueError('Pays ou préfixe requis.')
        if self.prefix and not re.fullmatch(r'\+[1-9][0-9]{0,13}',self.prefix):
            raise ValueError('Préfixe international invalide.')
        return self


class CampaignPolicy(Body):
    attempts_per_day: StrictInt = Field(default=2,ge=1,le=20)
    retry_minutes: StrictInt = Field(default=120,ge=0,le=1440)
    ring_seconds: StrictInt = Field(default=35,ge=15,le=60)


class CallingSettings(Body):
    request_id: UUID
    version: StrictInt = Field(ge=0)
    enabled: StrictBool = False
    default_number_id: UUID | None = None
    hours: list[Hours] = Field(default_factory=list,max_length=14)
    rules: list[RegionRule] = Field(default_factory=list,max_length=50)
    policy: CampaignPolicy = Field(default_factory=CampaignPolicy)

    @model_validator(mode='after')
    def consistent(self):
        if self.enabled and self.default_number_id is None:
            raise ValueError('Choisissez le numéro émetteur de la campagne.')
        self.hours=sorted(self.hours,key=lambda h:(h.weekday,h.start))
        if any(a.weekday==b.weekday and a.end>b.start for a,b in zip(self.hours,self.hours[1:])):
            raise ValueError('Les horaires se chevauchent.')
        if len({(r.country,r.prefix) for r in self.rules})!=len(self.rules):
            raise ValueError('Règle régionale en double.')
        self.rules=sorted(self.rules,key=lambda r:(r.country,r.prefix))
        return self


# The existing indexed, immutable settings event stores the versioned policy
# alongside its canonical settings version in the same transaction. Older events
# inherit the defaults; no unreviewed schema operation is needed on a live app.
POLICY_JOIN = '''LEFT JOIN LATERAL (
    SELECT e.details->'after'->'policy' AS value FROM staging.campaign_events e
    WHERE e.campaign_id=ca.id AND e.contact_id IS NULL AND e.action='calling.settings_changed'
    ORDER BY e.id DESC LIMIT 1) call_policy ON true'''


def settings(db,campaign_id):
    row=query(db,'''SELECT s.*,e.details->'after'->'policy' AS saved_policy
        FROM staging.voice_campaign_settings s LEFT JOIN LATERAL (
          SELECT details FROM staging.campaign_events WHERE campaign_id=s.campaign_id
            AND contact_id IS NULL AND action='calling.settings_changed' ORDER BY id DESC LIMIT 1
        ) e ON true WHERE s.campaign_id=:id''',id=campaign_id).mappings().first()
    if row is None:return None
    return {**row,'policy':CampaignPolicy.model_validate(row['saved_policy'] or {}).model_dump()}


def number(db,profile,identifier):
    row=query(db,'SELECT n.*,'+VERIFICATION_COLUMNS+' FROM staging.voice_numbers n '+DIRECTORY_JOIN+
        ' WHERE n.id=:id AND n.account_sid=:account',id=identifier,account=profile.account_sid).mappings().first()
    if not row or not all(row[k] for k in ('voice_enabled','is_present','is_active')) or not (row['fresh'] or row['in_grace']):
        raise HTTPException(409,'Le numéro émetteur doit être actif et vérifié dans votre compte Twilio.')
    return row


def regional_number(db,profile,campaign_id,destination):
    config=settings(db,campaign_id) if campaign_id else None
    if config is None:
        identifier=query(db,'SELECT id FROM staging.voice_numbers WHERE account_sid=:account AND number=:number',
                         account=profile.account_sid,number=profile.caller_number).scalar_one_or_none()
        if identifier is None:raise HTTPException(409,'Synchronisez les numéros Twilio avant d’appeler.')
        row=number(db,profile,identifier)
        return row['id'],row['number']
    try: country=phonenumbers.region_code_for_number(phonenumbers.parse(destination,None)) or ''
    except phonenumbers.NumberParseException: country=''
    rules=query(db,'''SELECT * FROM staging.voice_region_rules WHERE campaign_id=:id
        AND (country='' OR country=:country) AND (prefix='' OR starts_with(:destination,prefix))
        ORDER BY length(prefix) DESC,(country<>'') DESC,id LIMIT 1''',id=campaign_id,country=country,destination=destination).mappings().first()
    selected=rules['number_id'] if rules else config['default_number_id']
    if selected is None:
        raise HTTPException(409,'Choisissez le numéro émetteur de cette campagne.')
    row=number(db,profile,selected)
    return row['id'],row['number']


def campaign_allowed(db,user,campaign_id,now,automatic=False):
    campaign=campaigns.access(db,user,campaign_id)
    config=settings(db,campaign_id)
    if automatic and (not config or not config['enabled']):
        raise HTTPException(409,'Un administrateur doit choisir le numéro émetteur de cette campagne.')
    if config and config['hours'] and not within_hours(config['hours'],campaign['timezone'],now):
        raise HTTPException(409,'Cette campagne est hors de ses horaires d’appel.')
    return campaign


def attempt_limits(db,profile,destination,zone,now,campaign_id=None):
    config=settings(db,campaign_id) if campaign_id else None
    policy=config['policy'] if config else CampaignPolicy().model_dump()
    first=query(db,'''SELECT attempt_timezone FROM staging.voice_intents WHERE account_sid=:account
        AND destination=:destination ORDER BY created_at,id LIMIT 1''',account=profile.account_sid,destination=destination).scalar_one_or_none()
    from app.telephony.pool.config import installed as pool_installed
    has_pool=pool_installed(db)
    if has_pool:
        first=query(db,'''SELECT zone FROM (
            SELECT attempt_timezone AS zone,created_at,id FROM staging.voice_intents WHERE account_sid=:account AND destination=:destination
            UNION ALL SELECT context->>'attempt_timezone' AS zone,created_at,id FROM staging.pool_attempts WHERE account_sid=:account AND destination=:destination
            ) history WHERE zone IS NOT NULL ORDER BY created_at,id LIMIT 1''',account=profile.account_sid,destination=destination).scalar_one_or_none()
    # The first recorded timezone is stable across campaign switches. Changing
    # a campaign timezone cannot grant another daily allowance for this contact.
    zone=first or zone
    local=now.astimezone(ZoneInfo(zone))
    start=datetime.combine(local.date(),time.min,ZoneInfo(zone))
    end=datetime.combine(local.date()+timedelta(days=1),time.min,ZoneInfo(zone))
    row=query(db,'''SELECT max(consumed_at) AS last_attempt,
        count(*) FILTER (WHERE consumed_at>=:start AND consumed_at<:end) AS today
        FROM staging.voice_intents WHERE account_sid=:account AND destination=:destination AND consumed_at IS NOT NULL''',
        account=profile.account_sid,destination=destination,start=start,end=end).mappings().one()
    if has_pool:
        pool=query(db,'''SELECT max(c.taken_at) AS last_attempt,count(*) FILTER(WHERE c.taken_at>=:start AND c.taken_at<:end) AS today
            FROM staging.pool_attempts p JOIN staging.pool_commands c ON c.attempt_id=p.id AND c.action='originate'
            WHERE p.account_sid=:account AND p.destination=:destination AND p.intent_id IS NULL AND c.taken_at IS NOT NULL
            AND NOT p.context ? 'rejected_before_resource' ''',account=profile.account_sid,destination=destination,start=start,end=end).mappings().one()
        row=dict(today=row['today']+pool['today'],last_attempt=max((x for x in (row['last_attempt'],pool['last_attempt']) if x),default=None))
    if row['today']>=policy['attempts_per_day']:
        return zone,'daily_limit',end
    retry=timedelta(minutes=policy['retry_minutes'])
    if row['last_attempt'] and now<row['last_attempt']+retry:
        return zone,'cooldown',row['last_attempt']+retry
    return zone,None,None


def callback_for(db,contact_id):
    if not contact_id:return None
    return query(db,"SELECT * FROM staging.callbacks WHERE contact_id=:id AND status='scheduled' FOR UPDATE",id=contact_id).mappings().first()


def requested_callback_attempt(db,identifier,version,account,destination):
    if identifier is None:return False
    from app.telephony.pool.config import installed as pool_installed
    if pool_installed(db) and query(db,'''SELECT 1 FROM staging.pool_attempts p JOIN staging.pool_commands c
        ON c.attempt_id=p.id AND c.action='originate' AND c.taken_at IS NOT NULL
        WHERE p.account_sid=:account AND p.destination=:destination AND p.context->>'callback_id'=:id
        AND p.context->>'callback_version'=:version AND NOT p.context ? 'rejected_before_resource' LIMIT 1''',
        account=account,destination=destination,id=str(identifier),version=str(version)).first():return False
    # One exemption per explicitly scheduled version. An uncertain provider
    # outcome must never turn one callback into an unlimited retry loop.
    return not query(db,'''SELECT 1 FROM staging.voice_intents WHERE account_sid=:account AND destination=:destination
        AND callback_id=:id AND callback_version=:version AND consumed_at IS NOT NULL LIMIT 1''',
        id=identifier,version=version,account=account,destination=destination).first()


def prepare_context(db,actor,profile,destination,campaign_id=None,automatic=None):
    now=query(db,'SELECT clock_timestamp()').scalar_one()
    contact=query(db,'SELECT * FROM staging.contacts WHERE phone=:phone',phone=destination).mappings().first()
    # Free-entry manual calls stay manual. Only an explicit campaign action or
    # automatic queue binds a call to a campaign and its caller-ID rules.
    campaign=None
    if campaign_id:
        if automatic is not None:
            campaign=campaign_allowed(db,actor,campaign_id,now,True)
        else:
            # Campaign context enriches an explicit manual call; it must not
            # prevent dialling. Never attach a campaign the actor cannot view.
            try:campaign=campaigns.access(db,actor,campaign_id)
            except HTTPException:campaign_id=None
    # Every caller locks user -> dialer (if automatic) -> campaign -> canonical
    # contact -> callback -> account admission -> intent. Completion uses the
    # same order and never locks an intent before its CRM contact.
    if contact:
        contact=query(db,'SELECT * FROM staging.contacts WHERE id=:id FOR UPDATE',id=contact['id']).mappings().one()
        if contact['do_not_contact'] or (automatic is not None and contact['non_interested']):
            raise HTTPException(400,'Ce contact est marqué « Ne pas contacter ».' if contact['do_not_contact']
                else 'Ce contact est marqué « Non intéressé » et exclu du composeur automatique.')
    card=None
    if campaign and contact:
        if automatic is not None:card=campaigns.contact_access(db,campaign_id,contact['id'])
        else:
            card=query(db,'SELECT * FROM staging.campaign_contacts WHERE campaign_id=:campaign AND contact_id=:contact AND is_active',
                campaign=campaign_id,contact=contact['id']).mappings().first()
    if automatic is not None and campaign and not card:
        raise HTTPException(400,'Ce numéro ne figure pas dans la campagne choisie.')
    routing_campaign_id=campaign_id
    if automatic is None and not card:
        # History keeps a campaign link only for an actual membership; a free
        # number still uses an accessible campaign's caller selection.
        campaign_id=None
        campaign=None
    callback=callback_for(db,contact['id'] if contact else None)
    if callback and automatic is not None:
        if callback['owner_id']!=actor['id']:
            raise HTTPException(409,'Ce contact est réservé pour le rappel d’un autre agent.')
        if callback['due_at']>now:
            raise HTTPException(409,'Ce contact possède un rappel programmé plus tard.')
        if campaign_id!=callback['campaign_id']:
            raise HTTPException(400,'Appelez ce rappel depuis sa campagne d’origine.')
    if callback and automatic is None and (callback['owner_id']!=actor['id'] or callback['due_at']>now
            or campaign_id!=callback['campaign_id']):
        callback=None
    try:selected_id,caller=regional_number(db,profile,routing_campaign_id,destination)
    except HTTPException:
        if automatic is not None:raise
        selected_id,caller=regional_number(db,profile,None,destination)
    if caller==destination:raise HTTPException(400,'Le numéro à appeler doit être différent du numéro émetteur.')
    return dict(campaign_id=campaign_id,contact_id=contact['id'] if contact else None,
        callback_id=callback['id'] if callback else None,callback_version=callback['version'] if callback else None,
        membership_version=card['version'] if card else None,caller_number_id=selected_id,caller_number=caller,
        attempt_timezone=campaign['timezone'] if campaign else 'America/Toronto',
        dialer_generation=automatic['generation'] if automatic else None,
        dialer_browser_id=automatic['browser_id'] if automatic else None)


def authorize_context(db,actor,row,profile):
    now=query(db,'SELECT clock_timestamp()').scalar_one()
    if row['dialer_generation'] is not None:
        state=query(db,'SELECT * FROM staging.voice_dialer_sessions WHERE actor_id=:id FOR UPDATE',id=actor['id']).mappings().first()
        if (not state or state['mode']!='running' or state['generation']!=row['dialer_generation']
                or state['browser_id']!=row['dialer_browser_id'] or state['session_hash']!=row['session_hash']
                or state['lease_until']<=now or (row['callback_id'] is None and state['campaign_id']!=row['campaign_id'])):
            return False
    automatic=row['dialer_generation'] is not None
    if row['campaign_id'] and automatic:
        campaign_allowed(db,actor,row['campaign_id'],now,True)
    contact=query(db,'SELECT * FROM staging.contacts WHERE phone=:phone FOR UPDATE',phone=row['destination']).mappings().first()
    if row['contact_id'] and (not contact or contact['id']!=row['contact_id']):return False
    if contact:
        if contact['do_not_contact'] or (automatic and contact['non_interested']):
            return False
        if automatic and contact['profile'].get('preferred_language')=='en' and not query(db,
                "SELECT 1 FROM staging.campaign_events WHERE campaign_id=:id AND action='campaign.english_destination' LIMIT 1",id=row['campaign_id']).first():
            return False
        if row['campaign_id'] and automatic:campaigns.contact_access(db,row['campaign_id'],contact['id'])
        callback=callback_for(db,contact['id']) if automatic else None
        if row['callback_id'] and automatic:
            if (not callback or callback['id']!=row['callback_id'] or callback['version']!=row['callback_version']
                    or callback['owner_id']!=actor['id'] or callback['due_at']>now):return False
        elif callback:return False
    if row['caller_number_id']:
        selected=number(db,profile,row['caller_number_id'])
        if selected['number']!=row['caller_number']:return False
    elif row['caller_number']!=profile.caller_number:return False
    query(db,'SELECT pg_advisory_xact_lock(hashtextextended(:account,74192010))',account=profile.account_sid)
    from app.telephony.incoming_schema import occupancy
    if occupancy(db,profile.account_sid,actor['id'])['actor_busy']:return False
    # Explicit, due callbacks already passed owner/version/date checks above.
    # They are not cold-prospecting retries and must run at the requested time.
    return (row['dialer_generation'] is None or requested_callback_attempt(db,row['callback_id'],row['callback_version'],profile.account_sid,row['destination']) or
        attempt_limits(db,profile,row['destination'],row['attempt_timezone'],now,row['campaign_id'])[1] is None)
