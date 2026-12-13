"""Check the staged app through its HTML entry and temporary loopback port."""
import os,sys,subprocess
from verify_http import staging, HERE
name=sys.argv[1]
port=18719
with staging(name,port) as token:
    subprocess.run(['node',str(HERE/'accumulation_form.mjs'),str(port),name,*sys.argv[2:]],
                   env=dict(os.environ,STAGE_TOKEN=token),check=True)

