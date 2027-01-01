"""Test both ingress paths without an account, phone, Apple push, or public route."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

root = Path(__file__).resolve().parents[1]
cloud = root/'.refs/tunnel/cloudflared'
with tempfile.TemporaryDirectory() as tmp:
    project = Path(tmp)
    for name in ['scripts','target/release','.refs/tunnel','secrets']:
        (project/name).mkdir(parents=True)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port = str(sock.getsockname()[1])
    (project/'secrets/deployment.json').write_text('{"resource":"https://relay.example.invalid/mcp","issuer":"https://auth.example.invalid/"}')
    entry = project/'scripts/tunnel-lab.py'
    entry.write_text((root/'scripts/tunnel-lab.py').read_text().replace('18775',port))
    (project/'target/release/iphone-control').symlink_to(root/'target/release/iphone-control')
    private = project/'secrets'
    creds = private/'cloudflared.json'
    for name,value in [('owner.sha256','01'*32),('runner-device','02'*32),
                       ('cloudflared.json',json.dumps(dict(TunnelID='00000000-0000-0000-0000-000000000001',
                                                          TunnelSecret='fake',AccountTag='fake')))]:
        (private/name).write_text(value)
        (private/name).chmod(0o600)
    marker = project/'transport'
    env = dict(PATH=os.defpath,HOME=tmp,PHONE_IP='100.64.0.1',AUTH_MODE='local',BACKEND='mock')
    cmd = [sys.executable,'-I','-B',str(entry),'--attended-general']
    fake = project/'.refs/tunnel/cloudflared'
    fake.write_text('''#!/usr/bin/env python3
import json,os,sys,time
from pathlib import Path
assert 'PHONE_IP' not in os.environ and 'AUTH_MODE' not in os.environ
assert '--url' not in sys.argv and '--token' not in sys.argv
assert sys.argv[sys.argv.index('--metrics')+1]=='127.0.0.1:18777'
config=Path(sys.argv[sys.argv.index('--config')+1])
assert config.stat().st_mode & 0o077 == 0
assert 'fake' not in config.read_text()
Path('tested.yml').write_bytes(config.read_bytes())
time.sleep(30)
''')
    fake.chmod(0o700)
    marker.write_text('https')
    creds.chmod(0o644)
    result = subprocess.run(cmd,env=env,capture_output=True,timeout=6)
    assert result.returncode and b'unsafe named tunnel' in result.stderr
    creds.chmod(0o600)
    config = project/'tested.yml'
    for mode in ['https','both']:
        marker.write_text(mode)
        if mode == 'both':
            for name,value in [('tunnel-key','unused'),('tunnel-id','tunnel_mock'),
                               ('physical-tunnel-id','tunnel_attended')]:
                (private/name).write_text(value)
                (private/name).chmod(0o600)
            secure = project/'.refs/tunnel/tunnel-client'
            secure.write_text("""#!/usr/bin/env python3
from pathlib import Path
import sys
assert '--mcp.extra-headers' not in sys.argv
assert sys.argv[sys.argv.index('--mcp.oauth-trusted-origin')+1]=='https://auth.example.invalid'
Path('secure').write_text(sys.argv[sys.argv.index('--mcp.server-url')+1])
""")
            secure.chmod(0o700)
        proc = subprocess.Popen(cmd,env=env,stdout=subprocess.DEVNULL)
        try:
            for _ in range(70):
                if config.exists() and (mode=='https' or (project/'secure').exists()):
                    break
                assert proc.poll() is None
                time.sleep(.1)
            rules = json.loads(config.read_bytes())['ingress']
            assert rules[0]['service']=='http://127.0.0.1:'+port
            assert rules[0]['originRequest']=={'httpHostHeader':'127.0.0.1'}
            assert rules[1:]==[{'service':'http_status:404'}]
            if mode=='both':
                assert (project/'secure').read_text()==rules[0]['service']+'/mcp'
                time.sleep(.6)
                assert proc.poll() is None
            check = [cloud,'tunnel','--config',config,'ingress']
            subprocess.run(check+['validate'],check=True,capture_output=True)
            for path in ['/mcp','/control-event','/control-ws','/.well-known/oauth-protected-resource','/.well-known/oauth-protected-resource/mcp',
                         '/health','/metrics','/mcp/debug','/mcp/','/','.other.dev/mcp']:
                url = 'https://relay.example.invalid'+path
                result = subprocess.run(check+['rule',url],capture_output=True,text=True,check=True)
                expected = 0 if path in ('/mcp','/control-event','/control-ws','/.well-known/oauth-protected-resource',
                                        '/.well-known/oauth-protected-resource/mcp') else 1
                assert f'Matched rule #{expected}' in result.stdout+result.stderr
            config.unlink()
        finally:
            proc.terminate()
            proc.wait(timeout=10)
print('PASS named tunnel, exact ingress rules, OAuth, single relay, fallback and credential isolation')
