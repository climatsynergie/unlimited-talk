"""Install tested root access rendering; never restart, register or dial an agent.

Run only after exact-main Foundation and VM Hunter CI have passed. The ordinary
protected release consumes this explicit configuration later. Backups stay private
on the host. No password, provider credential or customer record is read here.
"""
import hashlib,json,re,subprocess,sys
from pathlib import Path

revision=sys.argv[1]
assert re.fullmatch('[a-f0-9]{40}',revision)
root=Path(__file__).resolve().parents[2]
subprocess.run([sys.executable,str(root/'qa-reports/tools/verify_pool_release_ci.py'),revision],check=True,cwd=root)
source=subprocess.check_output(['git','show',revision+':scripts/pool_runtime_release.py'],cwd=root)
previous='ba2951b961ee5ec24383d69ff3cf11739c518c29'
old=subprocess.check_output(['git','show',previous+':scripts/pool_runtime_release.py'],cwd=root)
payload=dict(revision=revision,previous=previous,source=source.decode(),
             sha256=hashlib.sha256(source).hexdigest(),previous_sha256=hashlib.sha256(old).hexdigest())
program=r'''
import datetime,fcntl,hashlib,importlib.machinery,importlib.util,json,os,stat,tempfile
from pathlib import Path
assert os.geteuid()==0
os.umask(0o077)
root=Path('/etc/unlimited-talk-staging')
operator=Path('/usr/local/sbin/unlimited-talk-server-dialer')
access=root/'server-dialer-pilot.json'
def protected(path):
    info=path.lstat()
    assert stat.S_ISREG(info.st_mode) and info.st_uid==0 and not info.st_mode&0o022 and info.st_nlink==1
    return info
def module(path,name):
    protected(path)
    loader=importlib.machinery.SourceFileLoader(name,str(path))
    spec=importlib.util.spec_from_loader(name,loader)
    value=importlib.util.module_from_spec(spec);loader.exec_module(value)
    return value
def atomic(path,data,mode):
    fd,name=tempfile.mkstemp(prefix='.team-',dir=path.parent)
    try:
        os.fchmod(fd,mode)
        with os.fdopen(fd,'wb') as stream:stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)
with open('/run/lock/unlimited-talk-staging-deploy.lock','a') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    release=Path('/srv/unlimited-talk-staging/current').resolve(strict=True)
    assert release.name in {'git-'+payload['previous'],'git-'+payload['revision']},'Operating release changed; review before continuing'
    deployer=module(Path('/usr/local/sbin/unlimited-talk-staging-deploy'),'team_scope_deployer')
    deployer.require_idle_calls(release)
    op_info=protected(operator);access_info=protected(access)
    old_operator=operator.read_bytes();old_access=access.read_bytes()
    new_operator=payload['source'].encode()
    assert hashlib.sha256(old_operator).hexdigest() in {payload['previous_sha256'],payload['sha256']},'Unreviewed host operator change'
    assert hashlib.sha256(new_operator).hexdigest()==payload['sha256']
    compile(new_operator,str(operator),'exec')
    stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    backup=root/'server-dialer-runtime/access-backups'/('team-'+stamp+'-'+payload['revision'][:12])
    backup.mkdir(parents=True,mode=0o700)
    atomic(backup/'operator.py',old_operator,0o600)
    atomic(backup/'access.json',old_access,0o600)
    desired={'version':2,'scope':'all_campaign_agents'}
    try:
        atomic(operator,new_operator,stat.S_IMODE(op_info.st_mode))
        installed=module(operator,'tested_team_scope_operator')
        installed.parse_access(json.loads(old_access))
        atomic(access,(json.dumps(desired,indent=2)+'\n').encode(),0o600)
        assert installed.agents()=='all'
        # Provenance/network preparation only. This never invokes activate.
        installed.preflight(payload['revision'])
    except BaseException:
        atomic(operator,old_operator,stat.S_IMODE(op_info.st_mode))
        atomic(access,old_access,stat.S_IMODE(access_info.st_mode))
        raise
    assert hashlib.sha256(operator.read_bytes()).hexdigest()==payload['sha256']
    assert json.loads(access.read_text())==desired
    print(json.dumps(dict(status='PASS',revision=payload['revision'],operator_sha256=payload['sha256'],
        backup=str(backup),agent_scope='all_campaign_agents',containers_restarted=False,
        runtime_changed=False,real_calls_created=0)))
'''
remote='payload='+repr(payload)+'\n'+program
compile(remote,'team-scope-remote','exec')
evidence=root/'qa-reports/evidence'
artifact=evidence/('team-scope-remote-'+hashlib.sha256(remote.encode()).hexdigest()[:12]+'.py')
if artifact.exists():assert artifact.read_text()==remote
else:artifact.write_text(remote)
result=subprocess.run(['ssh','-i','/home/codexdev/.ssh/unlimited-talk-staging','-o','IdentitiesOnly=yes',
    '-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','root@143.198.41.24','python3','-'],
    input=remote,text=True,capture_output=True,timeout=120)
print(result.stdout)
if result.returncode:print(result.stderr[-2500:])
raise SystemExit(result.returncode)
