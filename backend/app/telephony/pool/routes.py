"""Same-origin, authenticated controls. No external effects in request handlers."""
from uuid import UUID
from typing import Literal
from fastapi import APIRouter,Depends,Request,HTTPException
from pydantic import BaseModel,ConfigDict
from app.identity.service import authenticate,query
from app.identity.routes import same_origin
from app.telephony.pool import config,presence,runtime,core
from app.telephony.routes import profile

router=APIRouter(prefix='/api/telephony/pool',dependencies=[Depends(same_origin)])
class Control(BaseModel):
    model_config=ConfigDict(extra='forbid')
    action:Literal['start','pause','stop']
    registration_id:UUID|None=None
    campaign_id:UUID|None=None

@router.get('/session')
def session(request:Request):
    with request.app.state.engine.begin() as db:
        actor=authenticate(db,request)
        if not config.installed(db):return {'enabled':False,'campaigns':[],'agent':None,'active':None}
        state=presence.row(db,actor)
        public={k:state[k] for k in ('mode','campaign_id','registration_id','generation')} if state else None
        if public:public['owned_session']=state['session_hash']==actor['session_hash']
        return {'enabled':config.enabled() and getattr(request.app.state,'voice_calling_enabled',False),
            'campaigns':[dict(c) for c in presence.memberships(db,actor,getattr(request.app.state,'voice_profile',None))],
            'agent':public,'active':presence.active(db,actor)}

@router.post('/control')
def control(body:Control,request:Request):
    with request.app.state.engine.begin() as db:
        actor=authenticate(db,request)
        if not config.installed(db):raise HTTPException(409,'Le composeur partagé n’est pas disponible.')
        if body.action=='start' and not getattr(request.app.state,'voice_calling_enabled',False):raise HTTPException(409,'Les appels ne sont pas activés.')
        presence.control(db,actor,profile(request),body.registration_id,body.campaign_id,body.action)
    return {'ok':True}

@router.post('/calls/{identifier}/hangup')
def hangup(identifier:UUID,request:Request):
    with request.app.state.engine.begin() as db:
        actor=authenticate(db,request)
        presence.offer(db,actor,identifier)
        row=runtime.locked(db,identifier)
        if row.active and row.state!=core.State.ENDING:
            runtime.save(db,core.change(row,core.Action.END_CALL,state=core.State.ENDING),row)
    return {'ok':True}
