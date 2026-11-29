from contextlib import asynccontextmanager
import logging
import json
import traceback
import os
import re
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from cryptography.fernet import InvalidToken

from app.identity.routes import router as identity_router
from app.contacts.routes import router as contacts_router
from app.campaigns.routes import router as campaigns_router
from app.calendar.routes import router as calendar_router
from app.callbacks.routes import router as callbacks_router
from app.scheduling_routes import router as scheduling_router
from app.telephony.routes import router as telephony_router
from app.telephony.recording_routes import router as recording_router
from app.telephony.inbound_routes import router as inbound_router
from app.telephony.calling_routes import router as calling_router
from app.telephony.dialer_routes import router as dialer_router
from app.reporting.routes import router as reporting_router
from app.telephony.configuration import load_profile
from app.identity.security import encryption_key, validate_origin
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError, DBAPIError

from app.database import make_engine

logger = logging.getLogger('uvicorn.error')

# Long recording metadata requires the additive schema 11 migration.
COMPATIBLE_SCHEMA_REVISIONS = frozenset({'0011_long_recordings','0012_incoming_runtime'})
APP_ROOT = Path(__file__).resolve().parent
WEB_ROOT = APP_ROOT.parent / 'web'
WEB_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
           "connect-src 'self' https://eventgw.twilio.com wss://voice-js.roaming.twilio.com "
           "https://media.twiliocdn.com https://sdk.twilio.com; "
           "media-src 'self' blob: mediastream: https://media.twiliocdn.com https://sdk.twilio.com; "
           "font-src 'self'; object-src 'none'; base-uri 'none'; "
           "form-action 'self'; frame-ancestors 'none'")


@asynccontextmanager
async def lifespan(app):
    if os.environ.get('COMMUNICATIONS_MODE') == 'recovery_only':
        raise RuntimeError('Le profil de récupération est réservé au worker Voice.')
    if not (WEB_ROOT / 'index.html').is_file():
        raise RuntimeError('Built frontend is missing')
    app.state.identity_origin = validate_origin(os.environ['APP_ORIGIN'],os.environ.get('DB_DEPLOYMENT','local'))
    app.state.identity_cipher = encryption_key(os.environ['IDENTITY_KEY_FILE'])
    app.state.voice_profile = load_profile()
    app.state.voice_calling_enabled = os.environ.get('COMMUNICATIONS_MODE') in {'controlled_test', 'manual'}
    # One API process: five request slots + four single-connection background
    # processes + observer's two + optional shared scheduler's one = twelve.
    # The shared release requires a fourteen-connection role, leaving two for
    # operations. Every process keeps max_overflow=0.
    app.state.engine = make_engine(pool_size=5)
    yield
    app.state.engine.dispose()


app = FastAPI(title='Unlimited Talks', version='0.9.0', lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(identity_router)
app.include_router(contacts_router)
app.include_router(campaigns_router)
app.include_router(calendar_router)
app.include_router(callbacks_router)
app.include_router(scheduling_router)
app.include_router(telephony_router)
app.include_router(recording_router)
app.include_router(inbound_router)
app.include_router(calling_router)
app.include_router(dialer_router)
app.include_router(reporting_router)
from app.telephony.incoming_hooks import router as incoming_hooks_router
from app.telephony.incoming_routes import router as incoming_reception_router
from app.telephony.incoming_history import router as incoming_history_router
app.include_router(incoming_hooks_router)
app.include_router(incoming_reception_router)
app.include_router(incoming_history_router)
from app.telephony.pool.routes import router as pool_router
app.include_router(pool_router)
from app.telephony.pool.hooks import router as pool_hooks_router
app.include_router(pool_hooks_router)
app.mount('/assets', StaticFiles(directory=WEB_ROOT / 'assets', check_dir=False), name='assets')


@app.exception_handler(StarletteHTTPException)
async def http_error(request, error):
    translations = {'Not Found': 'Ressource introuvable.',
                    'Method Not Allowed': 'Méthode non autorisée.',
                    'Unauthorized': 'Connexion requise',
                    'Forbidden': 'Accès refusé.'}
    detail = translations.get(error.detail, error.detail) if isinstance(error.detail, str) else error.detail
    return JSONResponse(status_code=error.status_code, content={'detail': detail}, headers=error.headers)


@app.exception_handler(RequestValidationError)
async def validation_error(request, error):
    # Only known booking fields have public feedback; authentication errors
    # retain their generic redaction and never expose submitted values/context.
    from app.booking_validation import feedback
    route = getattr(request.scope.get('route'), 'path', '')
    public = feedback(route, error.errors())
    if public is not None:
        detail, code = public
        return JSONResponse(status_code=422, content={'detail': detail}, headers={'X-Error-Code': code})
    # Never echo submitted passwords, invitation tokens or OTPs in error bodies.
    return JSONResponse(status_code=422,content={'detail':[
        {'loc':list(item['loc']),'type':item['type'],'msg':'Valeur invalide'}
        for item in error.errors()]})


@app.middleware('http')
async def request_metadata(request: Request, call_next):
    request_id = uuid.uuid4().hex
    started = time.monotonic()
    failure=None
    try:
        response = await call_next(request)
    except Exception as error:
        # Diagnostic locations, never exception messages, request bodies,
        # tokens, query strings or customer fields.
        frames=traceback.extract_tb(error.__traceback__)
        app_frames=[]
        for frame in frames:
            try:relative=Path(frame.filename).resolve().relative_to(APP_ROOT)
            except ValueError:continue
            app_frames.append({'file':relative.as_posix(),'line':frame.lineno,'function':frame.name})
        failure={'exception_type':type(error).__name__,'frames':[
            {'file':Path(frame.filename).name,'line':frame.lineno,'function':frame.name}
            for frame in frames[-10:]],'app_frames':app_frames[-10:]}
        if isinstance(error,DBAPIError):
            sqlstate=getattr(error.orig,'sqlstate',None)
            if isinstance(sqlstate,str) and re.fullmatch('[A-Z0-9]{5}',sqlstate):
                failure['sqlstate']=sqlstate
        response=JSONResponse(status_code=500,content={'detail':'Une erreur est survenue. Réessayez ou communiquez la référence au responsable.'})
    response.headers['X-Request-ID'] = request_id
    response.headers['Cache-Control'] = 'public, max-age=31536000, immutable' if request.url.path.startswith('/assets/') and response.status_code == 200 else 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    duration_ms=round((time.monotonic()-started)*1000,1)
    # Frequent healthy phone polls must not rotate genuine incidents out of logs.
    if not failure and response.status_code<400 and duration_ms<1000:return response
    route=getattr(request.scope.get('route'),'path','unmatched')
    record={'event':'request_failed' if failure else 'http_request','request_id':request_id,
            'method':request.method,'route':route,'status':response.status_code,
            'duration_ms':duration_ms,
            'actor_id':getattr(request.state,'actor_id',None),'revision':os.environ.get('APP_REVISION','development'),
            'error_code':response.headers.get('X-Error-Code'),**(failure or {})}
    emit=logger.error if failure or response.status_code>=500 else logger.info
    emit(json.dumps(record,separators=(',',':')))
    return response


@app.get('/api/system')
def root():
    return {'application': 'Unlimited Talks', 'environment': 'staging',
            'milestone': 'voice_api', 'communications': os.environ.get('COMMUNICATIONS_MODE', 'disabled'),
            'business_features': 'voice_api', 'readiness': '/health/ready',
            'revision': os.environ.get('APP_REVISION', 'development')}


@app.get('/', include_in_schema=False)
@app.get('/connexion', include_in_schema=False)
@app.get('/invitation', include_in_schema=False)
@app.get('/reinitialisation', include_in_schema=False)
@app.get('/accueil', include_in_schema=False)
@app.get('/compte', include_in_schema=False)
@app.get('/admin/utilisateurs', include_in_schema=False)
@app.get('/admin/invitations', include_in_schema=False)
@app.get('/admin/journal', include_in_schema=False)
@app.get('/rappels', include_in_schema=False)
@app.get('/poste-appel', include_in_schema=False)
@app.get('/conversations', include_in_schema=False)
@app.get('/appels-entrants', include_in_schema=False)
@app.get('/calendrier', include_in_schema=False)
@app.get('/campagnes', include_in_schema=False)
@app.get('/admin/contacts', include_in_schema=False)
@app.get('/admin/tableau-de-bord', include_in_schema=False)
@app.get('/admin/imports', include_in_schema=False)
def web_app():
    return FileResponse(WEB_ROOT / 'index.html', headers={
        'Content-Security-Policy': WEB_CSP, 'X-Frame-Options': 'DENY',
        'Cross-Origin-Opener-Policy': 'same-origin',
        'Permissions-Policy': 'microphone=(self), camera=()',
    })


@app.get('/health/live')
def live():
    return {'status': 'alive', 'environment': 'staging'}


@app.get('/health/ready')
def ready(request: Request):
    try:
        with request.app.state.engine.connect() as connection:
            version = connection.execute(text('SELECT version_num FROM staging.alembic_version')).scalar_one()
            for table in ('identity_users','identity_sessions','identity_invitations',
                          'identity_password_resets','identity_recovery_codes','identity_audit','identity_rate_limits',
                          'contacts','contact_imports','contact_import_rows','contact_history',
                          'campaigns','campaign_stages','campaign_agents','campaign_contacts','contact_notes','campaign_events','appointments','appointment_events','callbacks','callback_events',
                          'voice_intents','voice_events','voice_recordings','voice_archive_jobs',
                          'inbound_queues','inbound_queue_agents','inbound_queue_events','inbound_followups','inbound_interactions','inbound_followup_events',
                          'voice_numbers','voice_directory_state','voice_campaign_settings','voice_region_rules','voice_dialer_sessions','voice_completion_jobs'):
                connection.execute(text('SELECT 1 FROM staging.' + table + ' LIMIT 0'))
            secret = connection.execute(text('SELECT mfa_secret FROM staging.identity_users WHERE mfa_secret IS NOT NULL LIMIT 1')).scalar_one_or_none()
            if secret:
                request.app.state.identity_cipher.decrypt(secret.encode())
            marker = connection.execute(text("SELECT value FROM staging.environment_metadata WHERE key='environment'")).scalar_one()
            if version=='0012_incoming_runtime':
                from app.telephony.incoming_schema import TABLES
                for table in TABLES:connection.execute(text('SELECT 1 FROM staging.'+table+' LIMIT 0'))
            if version not in COMPATIBLE_SCHEMA_REVISIONS or marker != 'staging':
                raise ValueError('Schema/environment mismatch')
            from app.telephony.pool import config as pool_config
            shared_ready=bool(pool_config.enabled() and pool_config.installed(connection) and pool_config.operational(connection))
    except (SQLAlchemyError, ValueError, InvalidToken):
        logger.warning('Staging database readiness failed')
        return JSONResponse(status_code=503, content={'status': 'not_ready'})
    return {'status': 'ready', 'environment': 'staging', 'database': 'connected',
            **({'shared_dialer_ready':shared_ready} if pool_config.enabled() else {}),
            'migration': version, 'communications': os.environ.get('COMMUNICATIONS_MODE', 'disabled'),
            'calling_enabled': getattr(request.app.state, 'voice_calling_enabled', False),
            'revision': os.environ.get('APP_REVISION', 'development')}
