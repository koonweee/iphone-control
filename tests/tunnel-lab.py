"""Exercise mock isolation with a stand-in client. No upstream connection or real keys."""
from pathlib import Path
import tempfile
import subprocess
import socket
import sys

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as tmp:
    project = Path(tmp)
    for folder in ['scripts', 'target/release', '.refs/tunnel', 'secrets']:
        (project/folder).mkdir(parents=True)
    # Give the stand-in its own loopback endpoint, even with the real lab live.
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = str(sock.getsockname()[1])
    launcher = (root/'scripts/tunnel-lab.py').read_text()
    (project/'scripts/tunnel-lab.py').write_text(launcher.replace('18771', port))
    (project/'target/release/iphone-control').symlink_to(root/'target/release/iphone-control')
    (project/'secrets/tunnel-id').write_text('tunnel_test')
    key = project/'secrets/tunnel-key'
    key.write_text('dummy')
    key.chmod(0o600)
    fake = project/'.refs/tunnel/tunnel-client'
    fake.write_text("""#!/usr/bin/env python3
import json,os,sys,urllib.request,urllib.error
from pathlib import Path
def arg(name):
    return sys.argv[sys.argv.index(name)+1]
assert os.getenv('BACKEND') is None and os.getenv('OPENAI_API_KEY') is None
assert arg('--mcp.server-url')=='http://127.0.0.1:18771/mcp'
header = Path(arg('--mcp.extra-headers').split('file:',1)[1])
assert not header.stat().st_mode & 0o077
body=json.dumps(dict(jsonrpc='2.0',id=1,method='tools/call',params=dict(name='iphone_start',arguments={}))).encode()
req=urllib.request.Request(arg('--mcp.server-url'),body,{'Accept':'application/json, text/event-stream','Content-Type':'application/json'})
try:
    urllib.request.urlopen(req,timeout=3)
    raise AssertionError()
except urllib.error.HTTPError as e:
    assert e.code==401
req.add_header('Authorization',header.read_text())
with urllib.request.urlopen(req,timeout=3) as r:
    assert json.loads(json.load(r)['result']['content'][0]['text'])['backend']=='mock'
Path('passed').touch()
""".replace('18771', port))
    fake.chmod(0o700)
    result = subprocess.run([sys.executable,project/'scripts/tunnel-lab.py'], cwd=project,
        env={'PATH':'/usr/bin:/bin','HOME':tmp,'BACKEND':'runner-device','OPENAI_API_KEY':'unused'},
        timeout=12,capture_output=True)
    assert (project/'passed').exists() and result.returncode==1
    assert sorted(p.name for p in (project/'secrets').iterdir())==['tunnel-id','tunnel-key']
print('PASS isolated mock, bearer and cleanup')

# No live credentials or phone. Run the actual binary with an inert TEST tailnet
# address and a fake connector that only checks auth rejection and metadata.
with tempfile.TemporaryDirectory() as tmp:
    project = Path(tmp)
    for folder in ['scripts', 'target/release', '.refs/tunnel', 'secrets']:
        (project/folder).mkdir(parents=True)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = str(sock.getsockname()[1])
    (project/'tests/fixtures').mkdir(parents=True)
    (project/'tests/fixtures/counter.json').write_text('{"bundle_id":"org.example.test","tap_bounds":[1,2,3,4]}')
    (project/'secrets/deployment.json').write_text('{"resource":"https://relay.example.invalid/mcp","issuer":"https://auth.example.invalid/"}')
    entry = project/'scripts/tunnel-lab.py'
    entry.write_text(launcher.replace('18775', port))
    binary = project/'target/release/iphone-control'
    binary.symlink_to(root/'target/release/iphone-control')
    for name, value in [('tunnel-id','tunnel_mock'),('physical-tunnel-id','tunnel_real'),
                        ('tunnel-key','dummy'),('owner.sha256','01'*32),('runner-device','02'*32)]:
        path = project/'secrets'/name
        path.write_text(value)
        path.chmod(0o600)
    fake = project/'.refs/tunnel/tunnel-client'
    fake.write_text("""#!/usr/bin/env python3
import sys,urllib.request,urllib.error,json
from pathlib import Path
assert '--mcp.extra-headers' not in sys.argv
assert sys.argv[sys.argv.index('--control-plane.tunnel-id')+1]=='tunnel_real'
url = sys.argv[sys.argv.index('--mcp.server-url')+1]
try:
    urllib.request.urlopen(url,b'{}',timeout=2)
    raise AssertionError()
except urllib.error.HTTPError as e:
    assert e.code==401
with urllib.request.urlopen(url[:-4]+'/.well-known/oauth-protected-resource/mcp',timeout=2) as r:
    assert json.load(r)['scopes_supported']==['iphone:control']
Path('checked').touch()
""")
    fake.chmod(0o700)
    env = dict(PATH='/usr/bin:/bin', HOME=tmp, PHONE_IP='100.64.0.1')
    for flag in ['--attended-general','--attended-phone-lab']:
        process = subprocess.run([sys.executable,entry,flag],cwd=project,env=env,
                                 timeout=12,capture_output=True)
        assert process.returncode == 1 and (project/'checked').exists()
        (project/'checked').unlink()
    for bind,mode in [('127.0.0.1','local'),('0.0.0.0','auth0')]:
        bad = subprocess.run([binary],env=dict(env, BACKEND='attended-general',
            KEY_FILE=str(project/'secrets/runner-device'), AUTH_MODE=mode,BIND=bind,PORT=port),
            timeout=4,capture_output=True)
        assert bad.returncode and b'requires OAuth and a private origin' in bad.stderr
    (project/'secrets/physical-tunnel-id').write_text('tunnel_mock')
    bad = subprocess.run([sys.executable,entry,'--attended-general'],env=env,
                         timeout=4,capture_output=True)
    assert b'Separate physical tunnel required' in bad.stderr
print('PASS attended modes, isolated tunnel, mandatory OAuth and loopback')
