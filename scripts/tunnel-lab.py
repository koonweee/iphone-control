"""Default private mock. General mode runs until stopped. Only the counter fixture expires. Run with --save-key once in a trusted interactive terminal."""
import getpass
import json
import uuid
import os
from pathlib import Path
import secrets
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
if sys.argv[1:] == ['--save-key']:
    if not sys.stdin.isatty():
        sys.exit('Interactive terminal required')
    value = getpass.getpass('Restricted OpenAI runtime key (hidden): ').strip()
    if not value.startswith('sk-') or value.startswith('sk-admin') or any(c.isspace() for c in value):
        sys.exit('Expected a restricted project key')
    with key.open('x') as f:
        f.write(value)
    sys.exit('Key saved locally. You can close this terminal.')
general = sys.argv[1:] == ["--attended-general"]
physical = general or sys.argv[1:] == ["--attended-phone-lab"]
if sys.argv[1:] and not physical:
    sys.exit('Use --save-key, --attended-phone-lab, --attended-general or no arguments')
# Only staged general-mode installations opt in. Neither the mock nor
# fixed-window fixture can inherit an HTTPS route from the environment.
external = general and (root/'docker').is_file()
marker = root / 'transport'
mode = marker.read_text().strip() if general and marker.exists() else 'secure'
if mode not in ('secure', 'https', 'both'):
    sys.exit('Invalid transport')
if mode != 'https':
    if key.is_symlink() or not key.is_file() or key.stat().st_mode & 0o077:
        sys.exit('Missing protected key. Run python3 scripts/tunnel-lab.py --save-key')
    tunnel = (private/('physical-tunnel-id' if physical else 'tunnel-id')).read_text().strip()
    if physical and tunnel == (private/'tunnel-id').read_text().strip():
        sys.exit('Separate physical tunnel required')
    if not tunnel.startswith('tunnel_') or not tunnel[7:].isalnum():
        sys.exit('Invalid tunnel ID')
port = '18775' if physical else '18771'
health_port = '18776' if physical else '18772'
deadline = time.monotonic()+600 if physical and not general else float('inf')
if physical:
    import re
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
    public = https_command(folder) if mode != 'secure' else None
    token = Path(folder)/'token'
    header = Path(folder)/'header'
    token.write_text(secrets.token_hex(32))
    header.write_text('Bearer '+token.read_text())
    settings = dict(env, AUTH_MODE='local',BACKEND='mock',TOKEN_FILE=str(token),PORT=port,BIND='127.0.0.1')
    if physical and not external:
        settings = dict(env, PORT=port, BIND='127.0.0.1',
                        BACKEND='attended-general' if general else 'attended-lab',
                        PHONE_IP=os.environ.get('PHONE_IP',''),
                        AUTH_MODE='auth0',AUTH0_ISSUER=issuer,
                        AUTH0_SUB_SHA256=(private/'owner.sha256').read_text().strip(),
                        MCP_URL=resource,
                        KEY_FILE=str(private/'runner-device'),MAX_EDGE='950')
        if general:
            if (root/'skydive').is_file():
                if (root/'outbound').is_file():
                    settings.update(BACKEND='outbound', OUTBOUND_TUNNEL='1')
                    settings.pop('PHONE_IP',None)
                settings['SKYDIVE_PYTHON']=str(root/'.refs/venv/bin/python')
            settings['STOP_ON_FINISH'] = os.environ.get('STOP_ON_FINISH','true')
            if 'SKYDIVE_PYTHON' in settings:
                config=dict(line.split('=',1) for line in (private/'apns.env').read_text().splitlines() if line.startswith('APNS_'))
                for k in ('APNS_ENV','APNS_TEAM_ID','APNS_KEY_ID','APNS_TOPIC'):
                    settings[k]=config[k]
                settings.update(APNS_KEY_FILE=str(private/'apns.p8'), APNS_TOKEN_FILE=str(private/'apns-device-token'))
        if general and (private/'apps.json').exists():
            settings['APPS_FILE'] = str(private/'apps.json')
        if not general:
            fixture = json.loads((root/'tests/fixtures/counter.json').read_text())
            if 'bundle_id' not in fixture:
                topic = next(line[11:] for line in (private/'apns.env').read_text().splitlines() if line.startswith('APNS_TOPIC='))
                fixture['bundle_id'] = topic.rsplit('.', 1)[0] + '.phonelab'
            settings['LAB_FIXTURE'] = json.dumps(fixture)
        print('GENERAL cross-app access until stopped.' if general else
              'Phone Lab fixture only for up to 10 minutes.', 'Ctrl-C to revoke.', flush=True)
    settings['TIMING_TRACE'] = os.environ.get('TIMING_TRACE', 'false')
    relay = None if external else subprocess.Popen(['target/release/iphone-control'],env=settings)
    children = [] if external else [relay]
    try:
        for _ in range(40):
            time.sleep(.1)
            if relay and relay.poll() is not None:
                sys.exit('Relay failed to bind')
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/health',timeout=1) as r:
                    if r.read()==b'ok':
                        break
            except OSError:
                pass
        else:
            sys.exit('Relay unavailable')
        connectors = []
        if public:
            verify_origin()
            # No ambient Cloudflare account credentials or auto-discovered config.
            connectors.append((public, dict(env, HOME=folder)))
        if mode != 'https':
            secure = ['.refs/tunnel/tunnel-client','run',
                '--control-plane.api-key','file:'+str(key),'--control-plane.tunnel-id',tunnel,
                '--mcp.server-url',f'http://127.0.0.1:{port}/mcp',
                *(['--mcp.oauth-trusted-origin',issuer.rstrip('/')] if physical else ['--mcp.extra-headers','Authorization: file:'+str(header),'--mcp.oauth-discovery','disabled']),
                '--health.listen-addr',f'127.0.0.1:{health_port}',
                '--log.format','json','--log.level','warn']
            connectors.append((secure, env))
        for command, environment in connectors:
            children.append(subprocess.Popen(command, env=environment))
        # Recover a failed connector independently. Never restart a healthy
        # relay, discard its lease or replay an input to switch routes.
        retry_at = {}
        while external or relay.poll() is None:
            for i, (command, environment) in enumerate(connectors, 0 if external else 1):
                if children[i].poll() is None:
                    continue
                if mode != 'both':
                    sys.exit('Connector stopped')
                if time.monotonic() >= retry_at.setdefault(i, time.monotonic()+10):
                    children[i] = subprocess.Popen(command, env=environment)
                    del retry_at[i]
            if time.monotonic() >= deadline:
                sys.exit(0)
            time.sleep(.3)
        sys.exit('Lab process stopped')
    finally:
        for p in reversed(children):
            p.terminate()
        for p in reversed(children):
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
