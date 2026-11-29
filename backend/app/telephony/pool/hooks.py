"""Signed TwiML; no REST redirect races with the provider's executing Dial."""
import asyncio
from uuid import UUID
from fastapi import APIRouter,Request,HTTPException
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool
from twilio.twiml.voice_response import VoiceResponse
from app.identity.service import query
from app.telephony.routes import signed_form
from app.telephony.twilio_voice import webhook_url,incoming_identity
from app.telephony.pool import core,ledger,runtime

router=APIRouter(prefix='/api/telephony/twilio')

def render(db,profile,row):
    response=VoiceResponse()
    if row.state==core.State.FINISHED or row.state==core.State.ENDING:
        response.hangup()
    elif row.state==core.State.OFFERED:
        query(db,'UPDATE staging.pool_attempts SET bridge_emitted_at=coalesce(bridge_emitted_at,clock_timestamp()) WHERE id=:id',id=row.id)
        dial=response.dial(caller_id=row.caller_number,answer_on_bridge=True,timeout=10,time_limit=1800,
            record='record-from-answer-dual',recording_status_callback=webhook_url(profile,'recording',row.id),
            recording_status_callback_method='POST',recording_status_callback_event='completed',
            action=webhook_url(profile,'pool-finish',row.id),method='POST')
        client=dial.client(url=webhook_url(profile,'pool-agent-answer',row.id),method='POST',
            status_callback=webhook_url(profile,'pool-agent-status',row.id),status_callback_method='POST',
            status_callback_event='initiated ringing answered completed')
        client.identity(incoming_identity(row.registration_id))
        client.parameter(name='Offer',value=str(row.id))
        response.hangup()
    else:
        response.pause(length=1)
        response.redirect(webhook_url(profile,'pool-wait',row.id),method='POST')
    return str(response)

def step(request,profile,identifier,params,*,answer=False):
    with request.app.state.engine.begin() as db:
        row=runtime.parent(db,profile,identifier,params,answer=answer)
    # Each operation uses canonical actor/contact/account ordering in its own
    # transaction, rather than selecting an actor after holding account locks.
    with request.app.state.engine.begin() as db:row=runtime.decide(db,identifier)
    if row.state==core.State.SCREENING and row.decision=='pass':
        with request.app.state.engine.begin() as db:row=runtime.assign_once(db,profile,identifier)
    with request.app.state.engine.begin() as db:
        row=runtime.locked(db,identifier)
        return row,render(db,profile,row)

def apply(request,profile,kind,identifier,params):
    with request.app.state.engine.begin() as db:
        if kind=='pool-status':return runtime.parent(db,profile,identifier,params)
        if kind=='pool-answer':return runtime.parent(db,profile,identifier,params,answer=True)
        if kind=='pool-agent-answer':return runtime.agent_answer(db,profile,identifier,params)
        if kind in {'pool-agent-status','pool-finish'}:return runtime.child_status(db,profile,identifier,params,finish=kind=='pool-finish')
        raise HTTPException(404,'Notification inconnue.')

async def callback(request,kind,identifier):
    profile,params=await signed_form(request,kind,identifier)
    if kind in {'pool-answer','pool-wait'}:
        if kind=='pool-answer':
            # Preserve the already-approved greeting while callee-only audio is
            # analysed. The greeting's outbound track is never sent to VM Hunter.
            row=await run_in_threadpool(apply,request,profile,kind,identifier,params)
            if row.state in {core.State.RINGING,core.State.SCREENING}:
                from app.telephony.vmhunter_screen import GREETING
                greeting=VoiceResponse()
                greeting.say(GREETING,language='fr-CA',voice='Polly.Chantal')
                greeting.redirect(webhook_url(profile,'pool-wait',identifier),method='POST')
                return Response(str(greeting),media_type='application/xml')
        # Hold this initial TwiML fetch, not a media participant. No DB connection
        # is held across sleeps or provider I/O; the worker handles analysis.
        end=asyncio.get_running_loop().time()+1.8
        first=True
        while True:
            row,xml=await run_in_threadpool(step,request,profile,identifier,params,answer=False)
            first=False
            if row.state!=core.State.SCREENING or row.actor_id is not None or asyncio.get_running_loop().time()>=end:break
            await asyncio.sleep(.075)
        return Response(xml,media_type='application/xml')
    await run_in_threadpool(apply,request,profile,kind,identifier,params)
    response=VoiceResponse()
    if kind=='pool-finish':response.hangup()
    return Response(str(response),media_type='application/xml')

async def safe_callback(request,kind,identifier):
    from sqlalchemy.exc import IntegrityError
    try:return await callback(request,kind,identifier)
    except (core.InvalidTransition,IntegrityError):
        raise HTTPException(403,'Notification sans appel associé.') from None

@router.post('/pool-answer/{identifier}')
async def answer(identifier:UUID,request:Request):return await safe_callback(request,'pool-answer',identifier)
@router.post('/pool-wait/{identifier}')
async def wait(identifier:UUID,request:Request):return await safe_callback(request,'pool-wait',identifier)
@router.post('/pool-status/{identifier}')
async def status(identifier:UUID,request:Request):return await safe_callback(request,'pool-status',identifier)
@router.post('/pool-agent-answer/{identifier}')
async def agent(identifier:UUID,request:Request):return await safe_callback(request,'pool-agent-answer',identifier)
@router.post('/pool-agent-status/{identifier}')
async def child(identifier:UUID,request:Request):return await safe_callback(request,'pool-agent-status',identifier)
@router.post('/pool-finish/{identifier}')
async def finish(identifier:UUID,request:Request):return await safe_callback(request,'pool-finish',identifier)
