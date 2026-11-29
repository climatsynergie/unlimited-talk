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
  with self.assertRaises(ValueError):m.patch_api(source,'1','all')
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
