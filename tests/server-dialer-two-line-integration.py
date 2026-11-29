"""Cold-start solo power dialing against the isolated real HTTP/PG fixture."""
import os,runpy
assert os.environ['DB_HOST']=='db' and os.environ['COMMUNICATIONS_MODE']=='disabled'
os.environ['POOL_TWO_LINE_FIXTURE']='1'
runpy.run_path('/tests/server-dialer-runtime-integration.py',run_name='__main__')
