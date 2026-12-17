"""Start only the sealed 33-product candidate on localhost, leaving production alone."""
import os
import socket
import sys
import subprocess
import time
import httpx
from materials import AREA,sha,read,save

port=8733
if (AREA/'active.json').exists():
    pin=read(AREA/'active.json')
    folder=(AREA/pin['release']).resolve()
    if folder.parent!=AREA or sha(folder/'seal.json')!=pin['sha256']:
        raise RuntimeError('候选指针与封包不匹配')
    edition=pin['sha256']
else:
    folder=AREA/'bundle'
    edition=sha(folder/'seal.json')
url=f'http://127.0.0.1:{port}'
def existing():
    try:
        data=httpx.get(url+'/health',trust_env=False,timeout=2).raise_for_status().json()
        if data.get('candidate')==edition and data['published'] is False and data['products']==33:return True
        raise RuntimeError('端口被其他服务占用。')
    except (httpx.ConnectError,httpx.ConnectTimeout):return False
def main():
    if existing():
        print('already running',url)
        return
    with socket.socket() as s:s.bind(('127.0.0.1',port))
    env={k:v for k,v in os.environ.items() if k.upper() in
         {'PATH','SYSTEMROOT','APPDATA','LOCALAPPDATA','WINDIR','COMSPEC','PATHEXT','USERPROFILE','TEMP','TMP','SYSTEMDRIVE'}}
    env.update(PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',NO_PROXY='localhost,127.0.0.1')
    cmd=[sys.executable,'-B','-X','utf8',str(folder/'app/serve.py'),str(port),edition]
    with (AREA/'preview.log').open('ab') as log:
        p=subprocess.Popen(cmd,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=log,
                           cwd=folder,creationflags=subprocess.CREATE_NO_WINDOW)
    save(AREA/'preview.json',dict(candidate=edition,pid=p.pid,port=port,published=False))
    for _ in range(80):
        if p.poll() is not None:raise RuntimeError('预览未能启动，请查看 preview.log。')
        if existing():
            print('candidate ready',url,edition)
            return
        time.sleep(.3)
    raise TimeoutError('预览启动超时')
if __name__=='__main__':main()
