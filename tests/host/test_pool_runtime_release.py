"""Root release rendering and capability checks, without Docker or credentials."""
import copy,importlib.util,json
from pathlib import Path
from unittest.mock import patch
import unittest
from uuid import uuid4
spec=importlib.util.spec_from_file_location('pool_release',Path(__file__).resolve().parents[2]/'scripts/pool_runtime_release.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class PoolReleaseTests(unittest.TestCase):
 def setUp(self):self.agent=str(uuid4())
 def test_yaml_patch_is_scoped_idempotent_and_keeps_placeholders(self):
  source='services:\n  api:\n    image: ${STAGING_IMAGE}\n    environment:\n      COMMUNICATIONS_MODE: webhooks_only\n      VMHUNTER_PILOT_FILE: /run/secrets/vmhunter_pilot\n    secrets: [existing]\n  worker:\n    environment:\n      COMMUNICATIONS_MODE: disabled\n    depends_on:\n      api:\n        condition: service_healthy\n'
  result=m.patch_api(source,'1',self.agent)
  self.assertEqual(result.count('SERVER_DIALER_ENABLED:'),1)
  self.assertIn('image: ${STAGING_IMAGE}',result)
  self.assertEqual(result.split('  worker:')[1],source.split('  worker:')[1])
  self.assertEqual(m.patch_api(result,'1',self.agent),result)
  self.assertIn('SERVER_DIALER_ENABLED: "0"',m.patch_api(result,'0',self.agent))
  self.assertIn('SERVER_DIALER_AGENT_IDS: "all"',m.patch_api(source,'1','all'))
  with self.assertRaises(ValueError):m.patch_api(source,'1','*')
 def test_all_agents_requires_an_explicit_version_two_scope(self):
  self.assertEqual(m.parse_access({'version':2,'scope':'all_campaign_agents'}),'all')
  self.assertEqual(m.parse_access({'version':1,'agent_ids':[self.agent]}),self.agent)
  for value in ({'version':1,'agent_ids':'all'}, {'version':2,'scope':'all'},
                {'version':2,'scope':'all_campaign_agents','extra':True},
                {'version':True,'agent_ids':[self.agent]}, {'version':1,'agent_ids':[]},
                {'version':1,'agent_ids':[self.agent,self.agent]}):
   with self.subTest(value=value),self.assertRaises(ValueError):m.parse_access(value)
 def test_all_agents_scope_is_identical_in_worker_environment(self):
  with patch.object(self,'agent','all'):
   self.test_worker_has_one_private_address_minimal_secrets_no_public_ports()
 def test_json_patch_keeps_every_existing_service_setting(self):
  data={'services':{'api':{'environment':{'COMMUNICATIONS_MODE':'webhooks_only'},'secrets':['existing']},'worker':{'image':'unchanged'}}}
  result=json.loads(m.patch_api(json.dumps(data),'1',self.agent))
  result['services']['api']['environment'].pop('SERVER_DIALER_ENABLED')
  result['services']['api']['environment'].pop('SERVER_DIALER_AGENT_IDS')
  self.assertEqual(result,data)
 def test_worker_has_one_private_address_minimal_secrets_no_public_ports(self):
  secrets={name:{'file':'/protected/'+name} for name in ('postgres_ca','runtime_password','voice_profile','vmhunter_pilot','identity_key','spaces_config')}
  api={'user':'10001:10001','read_only':True,'tmpfs':['/tmp:rw,noexec,nosuid,size=32m'],'cap_drop':['ALL'],'security_opt':['no-new-privileges:true'],'logging':{'driver':'json-file'},'environment':{'DB_HOST':'private-db','DB_USER':'ut_staging_runtime','APP_ORIGIN':'https://example.invalid','IDENTITY_KEY_FILE':'forbidden','SPACES_CONFIG_FILE':'forbidden','VMHUNTER_PILOT_FILE':'/run/secrets/vmhunter_pilot','VOICE_TEST_PROFILE_FILE':'/run/secrets/voice_profile'}}
  config={'services':{'api':api},'networks':{'staging':{'name':'protected-network'}},'secrets':secrets};before=copy.deepcopy(config)
  result=m.compose_worker(config,'image@sha256:abc',self.agent);worker=result['services']['pool']
  self.assertEqual(config,before)
  self.assertEqual(worker['networks'],{'staging':{'ipv4_address':'172.30.8.241'}})
  self.assertNotIn('ports',worker)
  self.assertNotIn('IDENTITY_KEY_FILE',worker['environment'])
  self.assertNotIn('spaces_config',result['secrets'])
  self.assertEqual(worker['environment']['SERVER_DIALER_AGENT_IDS'],self.agent)
  self.assertEqual(worker['environment']['DB_USER'],'ut_staging_runtime')
  self.assertTrue(worker['read_only']);self.assertEqual(worker['cap_drop'],['ALL'])
 def test_already_held_lock_never_takes_a_second_flock(self):
  with patch.object(m,'open',create=True,side_effect=AssertionError('unexpected lock')):
   with m.locked(True):pass
 def test_activation_and_rollback_keep_admission_closed_until_all_restarts_end(self):
  from contextlib import contextmanager,ExitStack
  import tempfile,io
  from types import SimpleNamespace
  for fail,scope in ((False,self.agent),(True,self.agent),(False,'all'),(True,'all')):
   with self.subTest(rollback=fail,scope=scope),tempfile.TemporaryDirectory() as folder,ExitStack() as stack:
    root=Path(folder);release=root/'release';release.mkdir();(release/'.env').write_text('synthetic')
    state=root/'state';state.mkdir();vmfolder=root/'vmhunter-runtime';vmfolder.mkdir()
    (vmfolder/'compose.json').write_text(json.dumps({'services':{'vmhunter':{'image':'vm-image','environment':{}}}}))
    (root/'deployment-template').mkdir()
    api={'environment':{'DB_USER':'ut_staging_runtime'},'user':'10001:10001','read_only':True,'tmpfs':['/tmp'],'cap_drop':['ALL'],'security_opt':['no-new-privileges:true'],'logging':{'driver':'local'}}
    config={'services':{'api':api},'networks':{'staging':{'name':'private'}},'secrets':{k:{'file':'/protected/'+k} for k in ('postgres_ca','runtime_password','voice_profile','vmhunter_pilot')}}
    original=json.dumps(config)
    for path in (release/'compose.managed.yaml',root/'deployment-template/compose.managed.yaml'):path.write_text(original)
    enabled=[True];events=[];revision='a'*40
    @contextmanager
    def preserve(*args,**kwargs):
     self.assertTrue(enabled[0]);enabled[0]=False;events.append('admission-closed')
     try:yield
     finally:enabled[0]=True;events.append('admission-restored')
    deployer=SimpleNamespace(require_idle_calls=lambda _:None,preserve_calling=preserve)
    vm=SimpleNamespace(command=lambda _:['docker','compose','vm-observer'])
    def command(args,**kwargs):
     if args[:3]==['docker','image','inspect']:
      return json.dumps([{'Config':{'Labels':{'org.opencontainers.image.revision':revision,'io.unlimitedtalk.pool-observer':'1'}}}])
     if args[:3]==['docker','network','inspect']:return json.dumps([{'Containers':{}}])
     if 'config' in args:return json.dumps(config)
     if 'up' in args or 'stop' in args:
      self.assertFalse(enabled[0],'A container was restarted while calls could begin')
      events.append('restart')
      if fail and 'up' in args and 'pool' not in args and any(str(x).endswith('state/compose.json') for x in args):raise RuntimeError('synthetic worker startup failure')
     if 'exec' in args:return 'verified_twilio_tls'
     return ''
    def health(*args,**kwargs):return io.StringIO(json.dumps(dict(revision=revision,calling_enabled=enabled[0],shared_dialer_ready=True)))
    for key,value in [('ROOT',root),('STATE',state),('current',lambda _: (release,{'image':'api-image'})),('agents',lambda:scope),('protected',lambda _:None),('module',lambda path,name:deployer if name=='pool_api_release' else vm),('budget',lambda _:{}),('refresh_egress',lambda:None),('run',command)]:stack.enter_context(patch.object(m,key,value))
    stack.enter_context(patch.object(m.urllib.request,'urlopen',side_effect=health))
    if fail:
     with self.assertRaises(RuntimeError):m.activate(revision,deployment_lock_held=True)
     self.assertEqual((release/'compose.managed.yaml').read_text(),original)
    else:m.activate(revision,deployment_lock_held=True)
    self.assertTrue(enabled[0]);self.assertEqual(events[0],'admission-closed');self.assertEqual(events[-1],'admission-restored')
 def test_egress_retains_the_canonical_iptables_tcp_match(self):
  from types import SimpleNamespace
  import subprocess
  rules=[['-j','RETURN']]
  def call(args,**kwargs):
   self.assertEqual(args[0],'iptables')
   op=args[1]
   if op=='-S':return '\n'.join(['-N '+m.CHAIN,*['-A '+m.CHAIN+' '+' '.join(r) for r in rules]])
   if op=='-I' and args[2]==m.CHAIN:
    rule=args[4:]
    # Real iptables -S emits the implicit tcp match explicitly.
    if '-p' in rule and '-m' not in rule:
     index=rule.index('-p')+2;rule=rule[:index]+['-m','tcp']+rule[index:]
    rules.insert(0,rule)
   if op=='-D' and args[2]==m.CHAIN:rules.remove(args[3:])
   return ''
  def exists(args,**kwargs):
   if args[1]=='-S':return SimpleNamespace(returncode=0)
   if args[2]=='UT-STAGING-EGRESS':return SimpleNamespace(returncode=0)
   return SimpleNamespace(returncode=0 if args[3:] in rules else 1)
  with patch.object(m.socket,'getaddrinfo',return_value=[(2,1,6,'',('13.226.138.8',443))]),patch.object(m,'run',side_effect=call),patch.object(m.subprocess,'run',side_effect=exists):
   m.refresh_egress()
  self.assertTrue(any(r[-2:]==['-j','ACCEPT'] for r in rules),'Twilio ACCEPT was deleted by canonical -m tcp rendering')
