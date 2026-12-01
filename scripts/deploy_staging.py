#!/usr/bin/env python3
"""Root-owned, forced-command staging deployer. Reads one bounded JSON request.

This file is installed by an administrator, never executed from a checkout by CI.
The deployment key cannot choose a shell command, host path or database target.
"""
import fcntl
from contextlib import contextmanager
import importlib.util
import importlib.machinery
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

REPOSITORY = 'climatsynergie/unlimited-talk'
REGISTRY_IMAGE = 'ghcr.io/climatsynergie/unlimited-talk-api'
ROOT = Path('/etc/unlimited-talk-staging')
BASE = Path('/srv/unlimited-talk-staging')
TEMPLATE = ROOT / 'deployment-template'
VOICE_OPERATOR = Path('/root/unlimited-talk-voice-tools/control_manual_voice.py')
POOL_OPERATOR = Path('/usr/local/sbin/unlimited-talk-server-dialer')
DIALER_SCHEMAS = frozenset({'0010_dialer', '0011_long_recordings', '0012_incoming_runtime'})


class ActiveCallsError(RuntimeError):
    pass


class CallingResumeError(RuntimeError):
    pass


def parse_request(raw):
    if len(raw.encode()) > 16384:
        raise ValueError('Request too large')
    request = json.loads(raw)
    if not isinstance(request, dict) or set(request) != {'revision', 'image', 'registry_user', 'token'}:
        raise ValueError('Unexpected deployment request fields')
    if not all(isinstance(v, str) for v in request.values()):
        raise ValueError('Request values must be strings')
    if not re.fullmatch(r'[a-f0-9]{40}', request['revision']):
        raise ValueError('A complete commit SHA is required')
    if not re.fullmatch(re.escape(REGISTRY_IMAGE) + r'@sha256:[a-f0-9]{64}', request['image']):
        raise ValueError('Only the approved registry image by digest is allowed')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', request['registry_user']):
        raise ValueError('Invalid registry username')
    if not 20 <= len(request['token']) <= 8192 or any(c.isspace() for c in request['token']):
        raise ValueError('Invalid ephemeral registry token')
    return request


def github(path, token):
    req = urllib.request.Request('https://api.github.com/repos/' + REPOSITORY + '/' + path,
                                 headers={'Authorization': 'Bearer ' + token,
                                          'User-Agent': 'unlimited-talk-staging-deployer',
                                          'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(req, timeout=15) as response:
        return json.load(response)


def run(args, *, env=None, data=None, timeout=180):
    result = subprocess.run(args, env=env, input=data, text=True,
                            capture_output=True, timeout=timeout)
    if result.returncode:
        # Do not echo credentials, arbitrary image output or command arguments.
        raise RuntimeError('Deployment command failed: ' + args[0] + ' ' + args[1])
    return result.stdout.strip()


def compose(release, *args, env=None, data=None, timeout=180):
    command = ['docker', 'compose', '--project-directory', str(release)]
    if (release / '.env').is_file():
        command += ['--env-file', str(release / '.env')]
    return run([*command, '-f', str(release / 'compose.managed.yaml'), *args],
               env=env, data=data, timeout=timeout)


def switch_current(release):
    link = BASE / ('.current-' + str(os.getpid()))
    link.symlink_to(release)
    os.replace(link, BASE / 'current')


def copy_gateway_template(source, destination):
    # This static Nginx configuration contains no credentials. The gateway runs
    # as uid 101 and cannot read a root-only copy of a private host template.
    shutil.copy2(source, destination)
    destination.chmod(0o644)


def check_health(revision=None):
    with urllib.request.urlopen('http://127.0.0.1:8110/health/ready', timeout=8) as response:
        result = json.load(response)
    safe_mode = (result.get('communications') == 'disabled' and not result.get('calling_enabled', False)
                 or result.get('communications') == 'webhooks_only' and result.get('calling_enabled') is False)
    if result.get('status') != 'ready' or result.get('environment') != 'staging' or not safe_mode:
        raise RuntimeError('Staging readiness check failed')
    if revision and result.get('revision') != revision:
        raise RuntimeError('Running revision differs from approved commit')
    return result


def calling_state(release):
    """Read an exact deployed revision, including its persisted calling mode."""
    if release.parent != BASE / 'releases' or not re.fullmatch(r'git-[a-f0-9]{40}', release.name):
        raise ValueError('Unexpected current release')
    with urllib.request.urlopen('http://127.0.0.1:8110/health/ready', timeout=8) as response:
        state = json.load(response)
    mode = state.get('communications')
    if (state.get('status') != 'ready' or state.get('environment') != 'staging'
            or state.get('revision') != release.name[4:]
            or mode not in {'webhooks_only', 'manual'}
            or state.get('calling_enabled') is not (mode == 'manual')):
        raise RuntimeError('Unexpected calling state')
    return state


def require_idle_calls(release, *, env=None):
    code = """from app.database import make_engine
from sqlalchemy import text
engine=make_engine()
try:
 with engine.connect() as db:
  db.execute(text('SET TRANSACTION READ ONLY'))
  active=db.execute(text("SELECT count(*) FROM staging.voice_intents WHERE state IN ('reserved','authorized','ringing','answered') AND (state<>'reserved' OR expires_at>clock_timestamp())")).scalar_one()
  if db.execute(text("SELECT to_regclass('staging.inbound_calls')")).scalar_one() is not None:
   active+=db.execute(text("SELECT count(*) FROM staging.inbound_calls WHERE state<>'finished' OR EXISTS(SELECT 1 FROM staging.inbound_offers o WHERE o.call_id=inbound_calls.id AND o.state<>'finished')")).scalar_one()
  if db.execute(text("SELECT to_regclass('staging.voice_dialer_sessions')")).scalar_one() is not None:
   active+=db.execute(text("SELECT count(*) FROM staging.voice_dialer_sessions WHERE mode IN ('running','booking') AND lease_until>clock_timestamp()")).scalar_one()
  if db.execute(text("SELECT to_regclass('staging.pool_agents')")).scalar_one() is not None:
   active+=db.execute(text("SELECT count(*) FROM staging.pool_agents WHERE mode='ready'")).scalar_one()
   active+=db.execute(text("SELECT count(*) FROM staging.pool_attempts WHERE state<>'finished'")).scalar_one()
 print(active)
finally:engine.dispose()
"""
    result = compose(release, 'exec', '-T', 'api', 'python', '-', data=code, env=env)
    if not result.isdigit():
        raise RuntimeError('Call activity could not be verified')
    if int(result) != 0:
        raise ActiveCallsError('Finish active calls before deployment')


def calling_action(action, revision):
    """Reuse the installed, root-owned operator; never run code from an image."""
    if action not in {'disable', 'enable'} or not re.fullmatch(r'[a-f0-9]{40}', revision):
        raise ValueError('Unexpected calling operation')
    import stat
    info = VOICE_OPERATOR.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022:
        raise ValueError('Protected installed calling operator required')
    original_path = sys.path[:]
    try:
        sys.path.insert(0, str(VOICE_OPERATOR.parent))
        spec = importlib.util.spec_from_file_location('installed_voice_operator', VOICE_OPERATOR)
        operator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(operator)
        result = operator.operate(action, revision, deployment_lock_held=True)
        if result.get('revision') != revision or result.get('calling_enabled') is not (action == 'enable'):
            raise RuntimeError('Calling operation was not confirmed')
    finally:
        sys.path[:] = original_path


def pool_operator():
    import stat
    info = POOL_OPERATOR.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022:
        raise ValueError('Protected installed shared-dialer operator required')
    loader = importlib.machinery.SourceFileLoader('installed_pool_release', str(POOL_OPERATOR))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    operator = importlib.util.module_from_spec(spec)
    loader.exec_module(operator)
    return operator


@contextmanager
def preserve_calling(labels, previous, release, *, env=None):
    """Briefly close admission and restore only a previously enabled service.

    Used after main/CI/provenance and template validation, under the deploy lock.
    Explicitly disabled calling stays disabled. Failed deployments may resume
    only the healthy previous release, never an unhealthy replacement.
    """
    if labels.get('io.unlimitedtalk.schema') not in DIALER_SCHEMAS:
        yield
        return
    state = calling_state(previous)
    if not state['calling_enabled']:
        yield
        return
    if state.get('migration') not in DIALER_SCHEMAS:
        raise ValueError('Calling restoration requires a compatible dialer release')
    require_idle_calls(previous, env=env)
    try:
        calling_action('disable', state['revision'])
        # An authorization racing with the first check must finish before any
        # migration or replacement; failure restores the original calling mode.
        require_idle_calls(previous, env=env)
        yield
    finally:
        current = (BASE / 'current').resolve(strict=True)
        try:
            if current not in {previous, release}:
                raise ValueError('Unexpected restored release')
            restored = calling_state(current)
            if restored.get('migration') not in DIALER_SCHEMAS:
                raise ValueError('Calling schema changed')
            if not restored['calling_enabled']:
                calling_action('enable', restored['revision'])
        except Exception:
            raise CallingResumeError('Calling could not be restored; operator verification required') from None



def require_recording_compatibility(labels, previous):
    if labels.get('io.unlimitedtalk.schema') == '0012_incoming_runtime':
        state=calling_state(previous)
        identifier=compose(previous,'ps','-q','api')
        current=json.loads(run(['docker','inspect',identifier,'--format','{{json .Config.Labels}}']))
        if (state.get('migration') in {'0011_long_recordings','0012_incoming_runtime'}
                and current.get('io.unlimitedtalk.schema12-compatible')=='1'
                and current.get('io.unlimitedtalk.incoming-runtime')=='1'
                and current.get('io.unlimitedtalk.incoming-recovery')=='1'
                and current.get('org.opencontainers.image.revision')==state['revision']
                and current.get('org.opencontainers.image.source')=='https://github.com/'+REPOSITORY):return
        raise ValueError('Deploy the reviewed incoming compatibility release first')
    if labels.get('io.unlimitedtalk.schema') != '0011_long_recordings':
        return
    state = calling_state(previous)
    if state.get('migration') == '0011_long_recordings':
        return
    if state.get('migration') == '0010_dialer':
        identifier = compose(previous, 'ps', '-q', 'api')
        current = json.loads(run(['docker', 'inspect', identifier, '--format', '{{json .Config.Labels}}']))
        if (current.get('io.unlimitedtalk.schema11-compatible') == '1'
                and current.get('org.opencontainers.image.revision') == state['revision']
                and current.get('org.opencontainers.image.source') == 'https://github.com/' + REPOSITORY):
            return
    raise ValueError('Deploy the reviewed long-recording compatibility release first')


def require_identity_rollback_target(labels):
    if labels.get('io.unlimitedtalk.schema') == '0012_incoming_runtime':
        require_recording_compatibility(labels,(BASE/'current').resolve(strict=True))
        if check_health().get('migration') in {'0011_long_recordings','0012_incoming_runtime'}:return
        raise ValueError('Incoming compatibility is required')
    if labels.get('io.unlimitedtalk.schema') == '0011_long_recordings':
        running = check_health()
        require_recording_compatibility(labels, (BASE / 'current').resolve(strict=True))
        if running.get('migration') in DIALER_SCHEMAS:
            return
        raise ValueError('Long-recording compatibility is required')
    if labels.get('io.unlimitedtalk.schema') == '0010_dialer':
        running=check_health()
        if running.get('calling_enabled') is not False:
            raise ValueError('Disable calling before deploying the dialer release')
        if running.get('migration')=='0010_dialer':return
        if running.get('migration')=='0009_inbound' and running.get('revision')=='c59c839937eaa96b2d42c055c0efd82027d26070':return
        raise ValueError('Deploy the dialer compatibility release first')
    if labels.get('io.unlimitedtalk.schema') == '0009_inbound':
        running=check_health()
        if running.get('migration') == '0009_inbound': return
        if running.get('migration') == '0008_recordings' and running.get('revision') == 'acc101c5071beea7fc37553297e3529921e3aef1': return
        raise ValueError('Deploy the inbound compatibility release first')
    if labels.get('io.unlimitedtalk.schema') == '0008_recordings':
        running=check_health()
        if running.get('migration') == '0008_recordings':
            return
        if running.get('migration') == '0007_voice' and running.get('revision') == 'a8316b7b42850d95b2440b370077813a59563e22':
            return
        raise ValueError('Deploy the recording archive compatibility release first')
    if labels.get('io.unlimitedtalk.schema') == '0007_voice':
        running=check_health()
        if running.get('migration') == '0007_voice':
            return
        if running.get('migration') == '0006_callbacks' and running.get('revision') == '6e2c3c97a418f3bebde690f0c206e90ccbebfa6c':
            return
        raise ValueError('Deploy the Voice compatibility release first')
    if labels.get('io.unlimitedtalk.schema') == '0006_callbacks':
        running=check_health()
        if running.get('migration') == '0006_callbacks':
            return
        if running.get('migration') == '0005_calendar' and running.get('revision') == '5c626b006a3166f6bb308765938cd08bf2fda935':
            return
        raise ValueError('Deploy the callbacks compatibility release first')
    if labels.get('io.unlimitedtalk.schema') == '0005_calendar':
        running=check_health()
        if running.get('migration') == '0005_calendar':
            return
        if running.get('migration') == '0004_campaigns' and running.get('revision') == '0601ff555cc27e07057a499ac37ba349e399650e':
            return
        raise ValueError('Deploy the calendar compatibility release first')
    if labels.get('io.unlimitedtalk.schema') == '0004_campaigns':
        running=check_health()
        if running.get('migration') == '0004_campaigns':
            return
        if running.get('migration') == '0003_contacts' and running.get('revision') == '911177b3181d849115fa5cedd00dd4a21cfcda60':
            return
        raise ValueError('Deploy the campaign compatibility release first')
    if labels.get('io.unlimitedtalk.schema') == '0003_contacts':
        running=check_health()
        if running.get('migration') == '0003_contacts':
            return
        if running.get('migration') == '0002_identity' and running.get('revision') == '423e16b69b5ffbb2f2d7fd4846e0f50f90eaef3e':
            return
        raise ValueError('Deploy the contacts compatibility release first')
    if labels.get('io.unlimitedtalk.schema') != '0002_identity':
        return
    running = check_health()
    if running.get('migration') == '0002_identity':
        return
    if running.get('migration') == '0001_foundation' and running.get('revision') == 'd6ffee3e4d6d3cb293b433f2ff47e1b3e1445b0a':
        return
    raise ValueError('Deploy the identity compatibility release first')


def successful_ci_run(runs,revision,workflow='ci.yml'):
    return any(r.get('head_sha')==revision and r.get('head_branch')=='main'
        and r.get('head_repository',{}).get('full_name')==REPOSITORY
        and r.get('path')=='.github/workflows/'+workflow and r.get('event')=='push'
        and r.get('status')=='completed' and r.get('conclusion')=='success' for r in runs)


def deploy(request):
    revision, image, token = request['revision'], request['image'], request['token']
    main = github('commits/main', token)
    if main.get('sha') != revision:
        raise ValueError('Only current main can be deployed')
    runs = github('actions/workflows/ci.yml/runs?head_sha=' + revision + '&branch=main', token)
    if not successful_ci_run(runs.get('workflow_runs', []),revision):
        raise ValueError('Successful main-branch CI/publication is required')
    profile = json.loads((ROOT / 'postgres-runtime.json').read_text())
    network = json.loads((ROOT / 'deployment-network.json').read_text())
    previous = (BASE / 'current').resolve(strict=True)
    release = BASE / 'releases' / ('git-' + revision)
    with tempfile.TemporaryDirectory(prefix='staging-registry-', dir='/run') as credentials:
        env = {**os.environ, 'DOCKER_CONFIG': credentials, 'GH_TOKEN': token,
               'GH_CONFIG_DIR': credentials + '/gh', 'XDG_CACHE_HOME': credentials + '/cache'}
        run(['docker', 'login', 'ghcr.io', '--username', request['registry_user'], '--password-stdin'],
            env=env, data=token)
        run(['gh', 'attestation', 'verify', 'oci://' + image, '--repo', REPOSITORY,
             '--signer-workflow', REPOSITORY + '/.github/workflows/ci.yml',
             '--source-ref', 'refs/heads/main', '--source-digest', revision,
             '--deny-self-hosted-runners'], env=env, timeout=120)
        run(['docker', 'pull', image], env=env, timeout=300)
        labels = json.loads(run(['docker', 'image', 'inspect', image, '--format', '{{json .Config.Labels}}'], env=env))
        if labels.get('org.opencontainers.image.revision') != revision or labels.get('org.opencontainers.image.source') != 'https://github.com/' + REPOSITORY:
            raise ValueError('Image provenance labels do not match deployment request')
        if labels.get('io.unlimitedtalk.schema') not in {'0003_contacts','0004_campaigns','0005_calendar','0006_callbacks','0007_voice','0008_recordings','0009_inbound','0010_dialer','0011_long_recordings','0012_incoming_runtime'}:
            raise ValueError('This deployment template requires a compatible worker image')
        if labels.get('io.unlimitedtalk.schema') in {'0009_inbound','0010_dialer','0011_long_recordings','0012_incoming_runtime'} and labels.get('io.unlimitedtalk.inbound-config') != '1':
            raise ValueError('This deployment template requires inbound settings capability')
        if labels.get('io.unlimitedtalk.schema') == '0007_voice' and labels.get('io.unlimitedtalk.voice-runtime') != '1':
            raise ValueError('This deployment template requires the reviewed Voice worker capability')
        if labels.get('io.unlimitedtalk.schema') in {'0008_recordings','0009_inbound','0010_dialer','0011_long_recordings','0012_incoming_runtime'} and labels.get('io.unlimitedtalk.voice-archive') != '1':
            raise ValueError('This deployment template requires the recording archive capability')
        if labels.get('io.unlimitedtalk.schema') in DIALER_SCHEMAS and any(labels.get(k)!='1' for k in
                ('io.unlimitedtalk.voice-manual','io.unlimitedtalk.dialer-compatible','io.unlimitedtalk.dialer')):
            raise ValueError('This deployment template requires the reviewed dialer capability')
        if labels.get('io.unlimitedtalk.schema') == '0012_incoming_runtime' and any(labels.get(k)!='1' for k in ('io.unlimitedtalk.incoming-runtime','io.unlimitedtalk.schema12-compatible','io.unlimitedtalk.incoming-recovery')):
            raise ValueError('Incoming runtime compatibility required')
        release.mkdir(mode=0o750, parents=False, exist_ok=True)
        manifest = release / 'deployment.json'
        metadata = {'revision': revision, 'image': image}
        if manifest.exists() and json.loads(manifest.read_text()) != metadata:
            raise ValueError('Existing immutable release has different image metadata')
        if not manifest.exists():
            shutil.copy2(TEMPLATE / 'compose.managed.yaml', release / 'compose.managed.yaml')
            (release / 'scripts').mkdir(mode=0o755)
            copy_gateway_template(TEMPLATE / 'nginx.conf', release / 'scripts/nginx.conf')
            shutil.copy2(TEMPLATE / 'broker-start.sh', release / 'scripts/broker-start.sh')
            identity_config = json.loads((ROOT / 'identity-config.json').read_text())
            from urllib.parse import urlsplit
            origin = identity_config['origin']
            parsed_origin = urlsplit(origin)
            if parsed_origin.scheme != 'https' or not parsed_origin.hostname or any(c.isspace() for c in origin) or parsed_origin.path or parsed_origin.query or parsed_origin.fragment or parsed_origin.username:
                raise ValueError('Invalid staging HTTPS origin')
            settings = ('STAGING_APP_ORIGIN=' + origin + '\nSTAGING_IMAGE=' + image + '\nSTAGING_DB_HOST=' + profile['host'] +
                        '\nSTAGING_DB_CIDR=' + network['database_cidr'] + '\n')
            (release / '.env').write_text(settings)
            (release / '.env').chmod(0o600)
            manifest.write_text(json.dumps(metadata, indent=2) + '\n')
        config = json.loads(compose(release, 'config', '--format', 'json', env=env))
        if config['name'] != 'unlimited-talk-staging-managed' or set(config['services']) != {'api', 'migrate', 'gateway','broker','worker','dispatcher','voice-reconciler','voice-archiver'}:
            raise ValueError('Unexpected root-owned deployment template')
        if any(config['services'][name]['image'] != image for name in ('api','migrate','worker','dispatcher','voice-reconciler','voice-archiver')):
            raise ValueError('Migration and API must use the same tested image')
        if labels.get('io.unlimitedtalk.schema') in {'0011_long_recordings','0012_incoming_runtime'}:
            if labels.get('io.unlimitedtalk.long-recordings') != '1':
                raise ValueError('Long-recording runtime capability required')
            archiver = config['services']['voice-archiver']
            if (archiver.get('environment', {}).get('RECORDING_SCRATCH_DIR') != '/var/spool/unlimited-talk-recordings'
                    or not any(v.get('type') == 'volume' and v.get('target') == '/var/spool/unlimited-talk-recordings'
                               and not v.get('read_only', False) for v in archiver.get('volumes', []))):
                raise ValueError('Protected recording spool volume required')
        require_recording_compatibility(labels, previous)
        shared = labels.get('io.unlimitedtalk.pool-runtime') == '1'
        if shared:
            # Verify the matching media artifact before admission or data changes.
            pool_operator().preflight(revision)
        with preserve_calling(labels, previous, release, env=env):
            require_identity_rollback_target(labels)
            if labels.get('io.unlimitedtalk.schema') in DIALER_SCHEMAS:
                require_idle_calls(previous, env=env)
            # Migrations must follow expand/contract compatibility. Never
            # downgrade data automatically when application health checks fail.
            compose(release, 'up', '-d', '--no-deps', '--wait', 'broker', env=env)
            compose(release, 'run', '--rm', '--no-deps', 'migrate', env=env)
            if shared:
                compose(release, 'run', '--rm', '--no-deps', 'migrate',
                        'alembic', '-c', 'pool-alembic.ini', 'upgrade', 'head', env=env)
            switch_current(release)
            try:
                compose(release, 'up', '-d', '--no-deps', '--no-build', '--pull', 'never',
                        '--wait', '--wait-timeout', '120', 'api', 'gateway', 'worker','dispatcher','voice-reconciler','voice-archiver', env=env)
                check_health(revision)
            except Exception:
                compose(release,'stop','worker','dispatcher','voice-reconciler','voice-archiver',env=env)
                switch_current(previous)
                try:
                    previous_config=json.loads(compose(previous,'config','--format','json',env=env))
                    previous_workers=[name for name in ('worker','dispatcher','voice-reconciler','voice-archiver') if name in previous_config['services']]
                    compose(previous, 'up', '-d', '--no-deps', '--no-build', '--pull', 'never',
                            '--wait', '--wait-timeout', '120', 'api', 'gateway', *previous_workers, env=env)
                    check_health()
                except Exception:
                    raise RuntimeError('Deployment failed; previous application could not be restored. Database was not downgraded.') from None
                raise RuntimeError('Deployment failed; previous application restored. Database was not downgraded.') from None
        if shared:
            # Calling has been restored by preserve_calling. The shared mode is
            # withheld until all three matching revisions report operational.
            pool_operator().finish(revision, deployment_lock_held=True)
    result = {**metadata, 'status': 'ready', 'previous_release': previous.name,
              'deployed_at_epoch': int(time.time())}
    if labels.get('io.unlimitedtalk.schema') in DIALER_SCHEMAS:
        result['calling_enabled'] = calling_state(release)['calling_enabled']
    (ROOT / 'last-deployment.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        raise SystemExit('Only the installed forced-command deployer may run this operation')
    os.umask(0o077)
    with open('/run/lock/unlimited-talk-staging-deploy.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        request = parse_request(sys.stdin.read(16385))
        result = deploy(request)
        print(json.dumps(result))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        # Messages from these layers may contain server output. Keep CI output
        # bounded and omit the request/token. Details require operator inspection.
        if isinstance(error, ActiveCallsError):
            print('Deployment stopped: finish active calls and pause the dialers, then retry. Calling remains available.', file=sys.stderr)
        elif isinstance(error, CallingResumeError):
            print('Deployment stopped: calling could not be restored; operator verification is required.', file=sys.stderr)
        else:
            print('Staging deployment stopped: ' + type(error).__name__, file=sys.stderr)
        raise SystemExit(1)
