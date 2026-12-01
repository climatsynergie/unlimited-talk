"""Bounded shared history and queue-scoped reception, with private recording metadata."""
from uuid import UUID
from fastapi import APIRouter,Depends,HTTPException,Request
from app.identity.routes import same_origin
from app.identity.service import authenticate,query
from app.telephony.inbound_service import queue
from app.telephony.incoming_schema import installed
from app.telephony.client_appointment import enrich

router=APIRouter(prefix='/api/inbound',dependencies=[Depends(same_origin)])


@router.get('/history')
def shared_history(request:Request,before:UUID|None=None):
    """Shared read-only conversations; live reception and queue edits keep their ACL."""
    with request.app.state.engine.begin() as db:
        authenticate(db,request)
        if not installed(db):return {'items':[],'has_more':False}
        cursor=None
        if before:
            cursor=query(db,'SELECT received_at FROM staging.inbound_calls WHERE id=:id',id=before).scalar_one_or_none()
            if cursor is None:raise HTTPException(400,'Position d’historique invalide.')
        rows=query(db,'''SELECT c.id,c.received_at AS created_at,c.caller_number AS destination,c.called_number AS caller_number,
            c.state,c.outcome,u.display_name AS actor_name,q.name AS campaign_name,p.profile,
            coalesce(nullif(trim(p.profile->>'display_name'),''),nullif(trim(concat_ws(' ',p.profile->>'first_name',p.profile->>'last_name')),'')) AS contact_name
            FROM staging.inbound_calls c JOIN staging.inbound_queues q ON q.id=c.queue_id
            LEFT JOIN staging.identity_users u ON u.id=c.agent_id LEFT JOIN staging.contacts p ON p.phone=c.caller_number
            WHERE CAST(:before AS uuid) IS NULL OR (c.received_at,c.id)<(CAST(:stamp AS timestamptz),CAST(:before AS uuid))
            ORDER BY c.received_at DESC,c.id DESC LIMIT 21''',before=before,stamp=cursor).mappings().all()
        media=recordings(db,[r['id'] for r in rows[:20]])
        items=[]
        for row in rows[:20]:
            items.append(dict(row,recordings=[dict(sid=r['sid'],state=r['state'],duration=r['duration'],
                playback_path='/api/telephony/recordings/'+r['sid']+'/audio' if r['state']=='archived' else None)
                for r in media if r['call_id']==row['id']]))
        return {'items':items,'has_more':len(rows)>20}


def recordings(db,ids):
    if not ids:return []
    return query(db,'''SELECT r.sid,r.call_id,r.kind,r.duration,r.channels,r.state,j.archived_at
        FROM staging.inbound_recordings r LEFT JOIN staging.inbound_archive_jobs j ON j.recording_sid=r.sid
        WHERE r.call_id=ANY(CAST(:ids AS uuid[])) ORDER BY r.created_at,r.sid''',ids=[str(value) for value in ids]).mappings().all()


@router.get('/queues/{identifier}/calls')
def listing(identifier:UUID,request:Request,before:UUID|None=None):
    with request.app.state.engine.begin() as db:
        actor=authenticate(db,request);queue(db,actor,identifier)
        if not installed(db):return {'items':[],'has_more':False}
        cursor=None
        if before:
            cursor=query(db,'SELECT received_at FROM staging.inbound_calls WHERE queue_id=:queue AND id=:id',queue=identifier,id=before).scalar_one_or_none()
            if cursor is None:raise HTTPException(400,'Position d’historique invalide.')
        rows=query(db,'''SELECT c.id,c.received_at,c.connected_at,c.finished_at,c.caller_number,c.called_number,c.state,c.outcome,c.followup_id,
            c.agent_id,u.display_name AS agent_name,p.profile,p.id AS contact_id,
            coalesce(p.do_not_contact,false) AS do_not_contact,coalesce(p.non_interested,false) AS non_interested
            FROM staging.inbound_calls c
            LEFT JOIN staging.identity_users u ON u.id=c.agent_id LEFT JOIN staging.contacts p ON p.phone=c.caller_number
            WHERE c.queue_id=:queue AND (CAST(:before AS uuid) IS NULL OR (c.received_at,c.id)<(CAST(:stamp AS timestamptz),CAST(:before AS uuid)))
            ORDER BY c.received_at DESC,c.id DESC LIMIT 21''',queue=identifier,before=before,stamp=cursor).mappings().all()
        media=recordings(db,[row['id'] for row in rows[:20]])
        items=[{**row,'recordings':[{key:value for key,value in recording.items() if key!='call_id'}
            for recording in media if recording['call_id']==row['id']]} for row in rows[:20]]
        return {'items':enrich(db,items,phone_key='caller_number'),'has_more':len(rows)>20}
