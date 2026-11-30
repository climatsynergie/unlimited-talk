#!/usr/bin/env python3
"""Root-owned shared-dialer release, using the already attested API image.

No calls are originated here. Only the explicit agent ready action can admit
prospects. Run after both same-revision CI artifacts have been verified.
"""
import argparse
from contextlib import contextmanager
import copy,fcntl,importlib.machinery,importlib.util,ipaddress,json,os,re,socket,stat,subprocess,tempfile,time
from pathlib import Path
from uuid import UUID
import urllib.request

ROOT=Path('/etc/unlimited-talk-staging')
BASE=Path('/srv/unlimited-talk-staging')
STATE=ROOT/'server-dialer-runtime'
ADDRESS='172.30.8.241'
CHAIN='UT-POOL-EGRESS'
PILOT=ROOT/'server-dialer-pilot.json'

def run(args,*,data=None,timeout=150):
    result=subprocess.run(args,input=data,text=True,capture_output=True,timeout=timeout)
    if result.returncode:raise RuntimeError('Shared dialer operation failed: '+args[0]+' '+args[1])
    return result.stdout.strip()

def protected(path):
    value=path.lstat()
    if not stat.S_ISREG(value.st_mode) or value.st_uid!=0 or value.st_mode&0o022 or value.st_nlink!=1:
        raise ValueError('Protected root-owned release file required')

def atomic(path,value):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd,name=tempfile.mkstemp(prefix='.pool-',dir=path.parent)
    try:
        os.fchmod(fd,0o600)
        with os.fdopen(fd,'wb') as stream:stream.write(value);stream.flush();os.fsync(stream.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)

def module(path,name):
    protected(path)
    loader=importlib.machinery.SourceFileLoader(name,str(path))
    spec=importlib.util.spec_from_loader(name,loader);value=importlib.util.module_from_spec(spec);loader.exec_module(value)
    return value

def parse_access(value):
    if (isinstance(value,dict) and set(value)=={'version','scope'}
            and type(value['version']) is int and value['version']==2
            and value['scope']=='all_campaign_agents'):
        return 'all'
    if (not isinstance(value,dict) or set(value)!={'version','agent_ids'}
            or type(value['version']) is not int or value['version']!=1
            or not isinstance(value['agent_ids'],list) or not 1<=len(value['agent_ids'])<=20):
        raise ValueError('Explicit agent pilot required')
    ids=[str(UUID(x)) for x in value['agent_ids']]
    if len(set(ids))!=len(ids):raise ValueError('Duplicate pilot agent')
    return ','.join(ids)

def agents():
    protected(PILOT)
    return parse_access(json.loads(PILOT.read_text()))

def patch_api(source,enabled,identifiers):
    if enabled not in {'0','1'}:raise ValueError('Explicit admission mode required')
    if identifiers!='all' and (not identifiers or any(str(UUID(x))!=x for x in identifiers.split(','))):raise ValueError('Explicit agent scope required')
    values=dict(SERVER_DIALER_ENABLED=enabled,SERVER_DIALER_AGENT_IDS=identifiers)
    if source.lstrip().startswith('{'):
        data=json.loads(source);data['services']['api']['environment'].update(values)
        return json.dumps(data,indent=2)+'\n'
    match=re.search(r'(?m)^  api:\n(?P<body>.*?)(?=^  [a-zA-Z][\w-]*:|\Z)',source,re.S)
    if not match or len(re.findall(r'(?m)^  api:\s*$',source))!=1:raise ValueError('Unrecognised API template')
    block=match.group(0)
    if block.count('    environment:\n')!=1:raise ValueError('Ambiguous API environment')
    block=re.sub(r'(?m)^      SERVER_DIALER_(?:ENABLED|AGENT_IDS):[^\n]*\n','',block)
    block=block.replace('    environment:\n','    environment:\n'+''.join('      '+key+': '+json.dumps(value)+'\n' for key,value in values.items()),1)
    return source[:match.start()]+block+source[match.end():]

@contextmanager
def locked(already=False):
    if already:yield;return
    with open('/run/lock/unlimited-talk-staging-deploy.lock','a') as stream:
        fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB);yield

def current(revision):
    if not re.fullmatch('[a-f0-9]{40}',revision):raise ValueError('Complete revision required')
    release=(BASE/'current').resolve(strict=True)
    if release!=BASE/'releases'/('git-'+revision):raise ValueError('Approved current API revision required')
    protected(release/'deployment.json')
    manifest=json.loads((release/'deployment.json').read_text())
    if manifest['revision']!=revision or not re.fullmatch(r'ghcr.io/climatsynergie/unlimited-talk-api@sha256:[a-f0-9]{64}',manifest['image']):raise ValueError('Immutable tested API image required')
    labels=json.loads(run(['docker','image','inspect',manifest['image']]))[0]['Config']['Labels']
    if labels.get('io.unlimitedtalk.pool-runtime')!='1' or labels.get('org.opencontainers.image.revision')!=revision:raise ValueError('Tested pool runtime required')
    return release,manifest

def managed(release):
    return ['docker','compose','--project-directory',str(release),'--env-file',str(release/'.env'),'-f',str(release/'compose.managed.yaml')]

def worker_command(release):
    return ['docker','compose','--project-directory',str(STATE),'--env-file',str(release/'.env'),'-f',str(STATE/'compose.json')]

def preflight(revision):
    agents()
    vm=module(Path('/usr/local/sbin/unlimited-talk-vmhunter-worker-release'),'pool_vm_release')
    vm.verify(revision)

def refresh_egress():
    addresses=sorted({r[4][0] for r in socket.getaddrinfo('api.twilio.com',443,socket.AF_INET,socket.SOCK_STREAM)})
    if not addresses or any(not ipaddress.IPv4Address(value).is_global for value in addresses):raise ValueError('Public Twilio addresses required')
    if subprocess.run(['iptables','-S',CHAIN],capture_output=True).returncode:run(['iptables','-N',CHAIN])
    # iptables -S normalises the implicit protocol match to '-m tcp'. Keep
    # that canonical form, otherwise refresh would delete its own ACCEPT rule.
    desired=[['-d',value+'/32','-p','tcp','-m','tcp','--dport','443','-j','ACCEPT'] for value in addresses]
    for rule in desired:
        if subprocess.run(['iptables','-C',CHAIN,*rule],capture_output=True).returncode:run(['iptables','-I',CHAIN,'1',*rule])
    import shlex
    for line in run(['iptables','-S',CHAIN]).splitlines():
        parts=shlex.split(line)
        if parts[:2]==['-A',CHAIN] and parts[2:]!=['-j','RETURN'] and parts[2:] not in desired:run(['iptables','-D',CHAIN,*parts[2:]])
    if subprocess.run(['iptables','-C',CHAIN,'-j','RETURN'],capture_output=True).returncode:run(['iptables','-A',CHAIN,'-j','RETURN'])
    jump=['-s',ADDRESS+'/32','-j',CHAIN]
    if subprocess.run(['iptables','-C','UT-STAGING-EGRESS',*jump],capture_output=True).returncode:run(['iptables','-I','UT-STAGING-EGRESS','1',*jump])

def budget(release):
    # Administrator secret stays on this host and on stdin of the trusted API
    # interpreter; never in argv, logs, environment variables or release files.
    profile_path=ROOT/'postgres-runtime.json';password_path=ROOT/'postgres-admin-password'
    protected(profile_path);protected(password_path)
    value=json.loads(profile_path.read_text())
    if value['database']!='unlimited_talk_staging' or value['user']!='ut_staging_runtime' or not value['host'].startswith('private-') or not value['host'].endswith('.d.db.ondigitalocean.com'):raise ValueError('Private staging database required')
    credentials=dict(host=value['host'],port=25060,dbname=value['database'],user='doadmin',password=password_path.read_text().strip(),
        sslmode='verify-full',sslrootcert='/run/secrets/postgres_ca',connect_timeout=5)
    script='''import psycopg,json
config=json.loads(PAYLOAD)
with psycopg.connect(**config) as db:
 with db.cursor() as q:
  q.execute("SELECT current_setting('max_connections')::int-current_setting('superuser_reserved_connections')::int-current_setting('reserved_connections')::int,(SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend'),(SELECT rolconnlimit FROM pg_roles WHERE rolname='ut_staging_runtime')")
  usable,clients,limit=q.fetchone()
  assert usable>=20 and clients+2<=usable and limit in (12,14),'Review managed connection capacity'
  q.execute('ALTER ROLE ut_staging_runtime CONNECTION LIMIT 14')
  q.execute("SELECT rolconnlimit,rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname='ut_staging_runtime'")
  result=q.fetchone();assert result==(14,False,False,False)
print(json.dumps({'runtime_role_limit':14,'reserved_for_operations':2,'role_privileges_unchanged':True}))
'''.replace('PAYLOAD',repr(json.dumps(credentials)))
    return json.loads(run([*managed(release),'exec','-T','api','python','-'],data=script))

def compose_worker(config,image,identifiers):
    api=config['services']['api'];env=api['environment']
    keep={'APP_ENV','APP_ORIGIN','COMMUNICATIONS_MODE','DB_DEPLOYMENT','DB_PRIVATE_CIDR','DB_HOST','DB_NAME','DB_SSLMODE','DB_SSLROOTCERT','VOICE_TEST_PROFILE_FILE','DB_USER','DB_PASSWORD_FILE','VMHUNTER_PILOT_FILE'}
    service={key:copy.deepcopy(api[key]) for key in ('user','read_only','tmpfs','cap_drop','security_opt','logging')}
    service.update(image=image,pull_policy='never',command=['python','-m','app.telephony.pool.worker'],
        environment={key:value for key,value in env.items() if key in keep},
        networks={'staging':{'ipv4_address':ADDRESS}},secrets=['postgres_ca','runtime_password','voice_profile','vmhunter_pilot'],
        mem_limit='256m',cpus=.5,pids_limit=80,restart='on-failure:5',stop_grace_period='12s',
        healthcheck={'test':['CMD','python','-c',"import time,pathlib; assert time.time()-pathlib.Path('/tmp/pool-heartbeat').stat().st_mtime<30"],
                     'interval':'10s','timeout':'3s','retries':3,'start_period':'10s'})
    service['environment'].update(SERVER_DIALER_ENABLED='1',SERVER_DIALER_AGENT_IDS=identifiers,COMMUNICATIONS_MODE='manual')
    return dict(name='unlimited-talk-server-dialer',services={'pool':service},
        networks={'staging':{'external':True,'name':config['networks']['staging']['name']}},
        secrets={name:config['secrets'][name] for name in service['secrets']})

def activate(revision,*,deployment_lock_held=False):
    with locked(deployment_lock_held):
        release,manifest=current(revision);identifiers=agents()
        deployer=module(Path('/usr/local/sbin/unlimited-talk-staging-deploy'),'pool_api_release')
        deployer.require_idle_calls(release)
        vm=module(Path('/usr/local/sbin/unlimited-talk-vmhunter-worker-release'),'pool_vm_activate')
        vm_path=ROOT/'vmhunter-runtime/compose.json';protected(vm_path)
        vm_before=vm_path.read_bytes();vm_config=json.loads(vm_before)
        vm_service=vm_config['services']['vmhunter']
        labels=json.loads(run(['docker','image','inspect',vm_service['image']]))[0]['Config']['Labels']
        if labels.get('org.opencontainers.image.revision')!=revision or labels.get('io.unlimitedtalk.pool-observer')!='1':raise ValueError('Matching verified media worker required')
        network=json.loads(run(['docker','network','inspect','unlimited-talk-staging-managed_staging']))[0]
        if any(item.get('IPv4Address','').split('/')[0]==ADDRESS and not item.get('Name','').startswith('unlimited-talk-server-dialer-') for item in network.get('Containers',{}).values()):
            raise ValueError('Shared-worker address is already allocated')
        api_path=release/'compose.managed.yaml';template=ROOT/'deployment-template/compose.managed.yaml'
        for path in (api_path,template):protected(path)
        originals={path:path.read_bytes() for path in (api_path,template)}
        STATE.mkdir(mode=0o700,exist_ok=True)
        history=STATE/revision;history.mkdir(mode=0o700,exist_ok=True)
        for index,(path,content) in enumerate(originals.items()):
            if not (history/str(index)).exists():atomic(history/str(index),content)
        config=json.loads(run([*managed(release),'config','--format','json']))
        definition=compose_worker(config,manifest['image'],identifiers)
        capacity=budget(release)
        refresh_egress()
        # Reuse the API deployer's double idle check and admission closure.
        # No manual/incoming/shared call can start while the final API restart
        # is prepared. Success and rollback both restore the previous mode.
        with deployer.preserve_calling({'io.unlimitedtalk.schema':'0012_incoming_runtime'},release,release):
            try:
                vm_service['environment'].update(SERVER_DIALER_ENABLED='1',SERVER_DIALER_AGENT_IDS=identifiers)
                atomic(vm_path,(json.dumps(vm_config,indent=2)+'\n').encode())
                run([*vm.command(release),'up','-d','--pull','never','--force-recreate','--wait','--wait-timeout','60'],timeout=90)
                atomic(STATE/'compose.json',(json.dumps(definition,indent=2)+'\n').encode())
                run([*worker_command(release),'up','-d','--no-build','--pull','never','--wait','--wait-timeout','60'],timeout=90)
                # TLS handshake only: validate the scoped route/certificate without
                # authenticating, changing provider state or initiating a call.
                probe="import socket,ssl\nwith socket.create_connection(('api.twilio.com',443),timeout=5) as s:\n with ssl.create_default_context().wrap_socket(s,server_hostname='api.twilio.com') as tls:assert tls.getpeercert()\nprint('verified_twilio_tls')"
                if run([*worker_command(release),'exec','-T','pool','python','-'],data=probe,timeout=12)!='verified_twilio_tls':
                    raise RuntimeError('Twilio network boundary not verified')
                for path,content in originals.items():atomic(path,patch_api(content.decode(),'1',identifiers).encode())
                # Keep admission closed until every component is verified.
                # preserve_calling restores manual mode as the final operation.
                run([*managed(release),'up','-d','--no-deps','--no-build','--pull','never','--wait','--wait-timeout','120','api'],timeout=150)
                for _ in range(30):
                    with urllib.request.urlopen('http://127.0.0.1:8110/health/ready',timeout=5) as response:health=json.load(response)
                    if health.get('revision')==revision and health.get('calling_enabled') is False and health.get('shared_dialer_ready') is True:break
                    time.sleep(1)
                else:raise RuntimeError('Shared runtime readiness not confirmed')
            except Exception:
                # Never stop callbacks/workers if a person started a call during the
                # last verification window. Preserve the working revision for review.
                try:deployer.require_idle_calls(release)
                except Exception:raise RuntimeError('Activation unconfirmed; active calls and runtime preserved for operator review') from None
                for path,content in originals.items():atomic(path,content)
                atomic(vm_path,vm_before)
                if (STATE/'compose.json').exists():run([*worker_command(release),'stop','pool'])
                run([*vm.command(release),'up','-d','--pull','never','--force-recreate','--wait'])
                run([*managed(release),'up','-d','--no-deps','--wait','api'])
                raise
        with urllib.request.urlopen('http://127.0.0.1:8110/health/ready',timeout=5) as response:health=json.load(response)
        if health.get('revision')!=revision or health.get('calling_enabled') is not True or health.get('shared_dialer_ready') is not True:
            raise RuntimeError('Runtime installed; restored calling status requires operator review')
        result=dict(revision=revision,status='ready_for_agent_start',
            agent_scope='all_campaign_agents' if identifiers=='all' else 'pilot',
            pilot_agents=[] if identifiers=='all' else identifiers.split(','),
            automatic_real_calls_created=0,**capacity)
        atomic(STATE/'last-release.json',(json.dumps(result,indent=2)+'\n').encode())
        print(json.dumps(result),flush=True)
        return result

def finish(revision,*,deployment_lock_held=False):
    vm=module(Path('/usr/local/sbin/unlimited-talk-vmhunter-worker-release'),'pool_vm_finish')
    vm.rollout(revision,100000,deployment_lock_held=deployment_lock_held)
    return activate(revision,deployment_lock_held=deployment_lock_held)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['preflight','activate','refresh-egress']);p.add_argument('revision',nargs='?');a=p.parse_args()
    if os.geteuid()!=0:raise SystemExit('Root operator required')
    if a.action=='refresh-egress':refresh_egress()
    elif a.action=='preflight':preflight(a.revision)
    else:activate(a.revision)
