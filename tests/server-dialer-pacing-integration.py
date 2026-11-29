"""Execute adaptive pacing against the real isolated HTTP/PG runtime fixture."""
import os,runpy
assert os.environ['DB_HOST']=='db' and os.environ['COMMUNICATIONS_MODE']=='disabled'
os.environ['POOL_PACING_FIXTURE']='1'
runpy.run_path('/tests/server-dialer-runtime-integration.py',run_name='__main__')
