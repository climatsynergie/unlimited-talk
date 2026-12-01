"""Small daily booking pages; explicit call links win over labelled history matches."""
from app.identity.service import query
from app.calendar.phases import PHASE_SQL
from app.telephony.incoming_schema import installed


def daily(db,period,agent_id=None,before_at=None,before_id=None):
    since,until=period.bounds()
    query(db,"SET LOCAL statement_timeout='3s'")
    query(db,'SET LOCAL jit=off')
    incoming=installed(db)
    # A booking's call reference lives in its append-only creation event. Old
    # bookings have no reference: their history match is explicitly labelled.
    source="""CASE WHEN created.details->>'source_intent_id' ~ '^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$'
        THEN (created.details->>'source_intent_id')::uuid END"""
    incoming_sql=""" UNION ALL
        SELECT b.id,'incoming' AS direction,b.received_at AS at
        FROM staging.inbound_calls b
        WHERE source.id IS NULL AND b.agent_id=a.created_by AND b.caller_number=c.phone
          AND b.connected_at IS NOT NULL AND b.received_at<=a.created_at
          AND b.received_at>=a.created_at-interval '7 days'""" if incoming else ''
    rows=query(db,"""WITH page AS MATERIALIZED (
        SELECT * FROM staging.appointments
        WHERE created_at>=:since AND created_at<:until
        AND (CAST(:agent AS uuid) IS NULL OR created_by=CAST(:agent AS uuid))
        AND (CAST(:before AS uuid) IS NULL OR (created_at,id)<(CAST(:before_at AS timestamptz),CAST(:before AS uuid)))
        ORDER BY created_at DESC,id DESC LIMIT 21)
        SELECT a.id,a.created_at,a.starts_at,a.ends_at,a.timezone,a.notes,a.status,
            a.campaign_id,a.contact_id,a.created_by,c.phone,c.profile,
            u.display_name AS creator_name,ca.name AS campaign_name,"""+PHASE_SQL+""" AS phase,
            latest.details->'after'->'qualification' AS qualification,
            matched.id AS call_id,matched.direction AS call_direction,
            CASE WHEN source.id IS NOT NULL THEN 'explicit' WHEN matched.id IS NOT NULL THEN 'history' END AS call_association
        FROM page a JOIN staging.contacts c ON c.id=a.contact_id
        JOIN staging.identity_users u ON u.id=a.created_by JOIN staging.campaigns ca ON ca.id=a.campaign_id
        LEFT JOIN LATERAL (SELECT details FROM staging.appointment_events WHERE appointment_id=a.id
            AND action IN ('appointment.created','appointment.updated') ORDER BY id DESC LIMIT 1) latest ON true
        LEFT JOIN LATERAL (SELECT details FROM staging.appointment_events WHERE appointment_id=a.id
            AND action='appointment.created' ORDER BY id LIMIT 1) created ON true
        LEFT JOIN LATERAL (SELECT """+source+""" AS id) source ON true
        LEFT JOIN LATERAL (
            SELECT candidate.* FROM (
                SELECT i.id,'outgoing' AS direction,i.created_at AS at FROM staging.voice_intents i
                WHERE i.contact_id=a.contact_id AND i.consumed_at IS NOT NULL AND i.created_at<=a.created_at
                AND ((source.id IS NOT NULL AND i.id=source.id) OR
                     (source.id IS NULL AND i.actor_id=a.created_by AND i.created_at>=a.created_at-interval '7 days'))
                """+incoming_sql+"""
            ) candidate ORDER BY candidate.at DESC,candidate.id DESC LIMIT 1
        ) matched ON true ORDER BY a.created_at DESC,a.id DESC""",
        since=since,until=until,agent=agent_id,before=before_id,before_at=before_at).mappings().all()
    items=[dict(r,recordings=[]) for r in rows[:20]]
    outgoing=[str(r['call_id']) for r in items if r['call_direction']=='outgoing']
    inbound=[str(r['call_id']) for r in items if r['call_direction']=='incoming']
    media=[]
    if outgoing:
        media.extend(query(db,'''SELECT r.intent_id AS call_id,r.sid,r.state,r.duration,j.content_bytes
            FROM staging.voice_recordings r LEFT JOIN staging.voice_archive_jobs j ON j.recording_sid=r.sid
            WHERE r.intent_id=ANY(CAST(:ids AS uuid[])) ORDER BY r.created_at,r.sid''',ids=outgoing).mappings())
    if incoming and inbound:
        media.extend(query(db,'''SELECT r.call_id,r.sid,r.state,r.duration,j.content_bytes
            FROM staging.inbound_recordings r LEFT JOIN staging.inbound_archive_jobs j ON j.recording_sid=r.sid
            WHERE r.call_id=ANY(CAST(:ids AS uuid[])) ORDER BY r.created_at,r.sid''',ids=inbound).mappings())
    for item in items:
        item['recordings']=[dict(sid=r['sid'],state=r['state'],duration=r['duration'],
            playback_path='/api/telephony/recordings/'+r['sid']+'/audio'
                if r['state']=='archived' and r['content_bytes'] is not None else None)
            for r in media if r['call_id']==item['call_id']]
    total=query(db,'''SELECT count(*) FROM staging.appointments WHERE created_at>=:since AND created_at<:until
        AND (CAST(:agent AS uuid) IS NULL OR created_by=CAST(:agent AS uuid))''',since=since,until=until,agent=agent_id).scalar_one()
    return dict(items=items,total=total,day=period.start,timezone=period.zone,
        next_cursor=dict(id=str(items[-1]['id']),created_at=items[-1]['created_at']) if len(rows)>20 else None)
