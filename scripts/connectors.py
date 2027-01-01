"""Run the two private Mac connectors against the loopback Docker relay."""
import re
import json
import uuid
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

root = Path(__file__).resolve().parents[1]
os.chdir(root)
os.umask(0o077)
private = root / 'secrets'
private.mkdir(exist_ok=True)
key = private / 'tunnel-key'

port = '18775'
health_port = '18776'
if key.is_symlink() or not key.is_file() or key.stat().st_mode & 0o077:
    sys.exit('Missing protected key')
tunnel = (private/'physical-tunnel-id').read_text().strip()
if not tunnel.startswith('tunnel_') or not tunnel[7:].isalnum():
    sys.exit('Invalid tunnel ID')
config = json.loads((private/'deployment.json').read_text())
resource, issuer = config['resource'], config['issuer']
if not (re.fullmatch(r'https://[a-z0-9.-]+/mcp', resource)
        and re.fullmatch(r'https://[a-z0-9.-]+/', issuer)):
    sys.exit('Expected HTTPS resource ending in /mcp and issuer ending in /')


def https_command(folder):
    credentials = private / 'cloudflared.json'
    if (credentials.is_symlink() or not credentials.is_file()
            or credentials.stat().st_mode & 0o077 or credentials.stat().st_uid != os.getuid()):
        sys.exit('Missing or unsafe named tunnel credentials')
    try:
        data = json.loads(credentials.read_bytes())
        tunnel_id = str(uuid.UUID(data['TunnelID']))
        if not data['TunnelSecret'] or not data['AccountTag']:
            raise ValueError()
    except (KeyError, ValueError, TypeError, AttributeError):
        sys.exit('Invalid named tunnel credentials')
    # JSON is a YAML subset. Keep paths absolute even when launched by launchd.
    config = Path(folder) / 'config.yml'
    config.write_text(json.dumps({
        'tunnel': tunnel_id,
        'credentials-file': str(credentials),
        'ingress': [{
            'hostname': urllib.parse.urlsplit(resource).hostname,
            'path': '^/(control-event|control-ws|mcp|[.]well-known/oauth-protected-resource(/mcp)?)$',
            'service': 'http://127.0.0.1:' + port,
            'originRequest': {'httpHostHeader': '127.0.0.1'},
        }, {'service': 'http_status:404'}],
    }))
    return ['.refs/tunnel/cloudflared', 'tunnel', '--no-autoupdate',
            '--config', str(config), '--metrics', '127.0.0.1:18777',
            '--loglevel', 'warn', 'run', tunnel_id]


def verify_origin():
    url = 'http://127.0.0.1:' + port
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url+'/.well-known/oauth-protected-resource/mcp', timeout=2) as r:
        metadata = json.load(r)
    if (metadata.get('resource') != resource or metadata.get('authorization_servers') != [issuer]
            or metadata.get('scopes_supported') != ['iphone:control']):
        sys.exit('Unexpected OAuth discovery')
    try:
        opener.open(url+'/mcp', data=b'{}', timeout=2).close()
    except urllib.error.HTTPError as error:
        if error.code == 401 and 'resource_metadata=' in error.headers.get('WWW-Authenticate',''):
            return
    sys.exit('Missing OAuth challenge')


def stop(*_):
    raise SystemExit(0)
signal.signal(signal.SIGTERM, stop)
env = {'PATH':os.defpath, 'HOME':os.environ['HOME']}
with tempfile.TemporaryDirectory(dir=private) as folder:
    public = https_command(folder)
    children = []
    try:
        for _ in range(60):
            try:
                verify_origin()
                break
            except OSError:
                time.sleep(0.5)
        else:
            sys.exit("Relay unavailable")
        secure = ['.refs/tunnel/tunnel-client','run',
            '--control-plane.api-key','file:'+str(key),'--control-plane.tunnel-id',tunnel,
            '--mcp.server-url',f'http://127.0.0.1:{port}/mcp',
            '--mcp.oauth-trusted-origin',issuer.rstrip('/'),
            '--health.listen-addr',f'127.0.0.1:{health_port}',
            '--log.format','json','--log.level','warn']
        connectors = [(public, dict(env, HOME=folder)), (secure, env)]
        for command, environment in connectors:
            children.append(subprocess.Popen(command, env=environment))
        retry_at = {}
        while True:
            for i, (command, environment) in enumerate(connectors):
                if children[i].poll() is None:
                    continue
                if time.monotonic() >= retry_at.setdefault(i, time.monotonic()+10):
                    children[i] = subprocess.Popen(command, env=environment)
                    del retry_at[i]
            time.sleep(.3)
    finally:
        for p in reversed(children):
            p.terminate()
        for p in reversed(children):
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
