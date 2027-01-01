"""Install or manage a per-user Mac development relay. No system-wide daemon."""
from pathlib import Path
import ipaddress
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile

os.umask(0o077)
root = Path(__file__).resolve().parents[1]
home = Path.home()
config = json.loads((Path(os.environ.get('CONTROL_ROOT',root))/'secrets/deployment.json').read_text())
app = home/'Library/Application Support'/config['app_dir']
label = config['label']
agent = home/'Library/LaunchAgents'/(label+'.plist')
domain = 'gui/'+str(os.getuid())
job = domain+'/'+label


def ctl(*args):
    subprocess.run(['/bin/launchctl', *args], check=True)


def installed_mode():
    marker = app/'transport'
    return marker.read_text().strip() if marker.exists() else 'secure'


def install(update=False):
    if (app/'docker').is_file():
        sys.exit('Docker owns the relay. Use scripts/mac-docker.py or roll back first.')
    assets=Path(os.environ.get('CONTROL_ROOT',root))
    outbound=os.environ.get('OUTBOUND_TUNNEL','1' if update and (app/'outbound').is_file() else '0')=='1'
    ip = None if outbound else ipaddress.IPv4Address(os.environ['PHONE_IP'])
    if ip is not None and ip not in ipaddress.ip_network('100.64.0.0/10'):
        sys.exit('Expected tailnet IPv4')
    if update:
        if not app.is_dir() or (not outbound and plistlib.loads(agent.read_bytes())['EnvironmentVariables'].get('PHONE_IP')!=str(ip)):
            sys.exit('Expected installed service with matching phone address')
    elif agent.exists() or app.exists():
        sys.exit('Already installed. Stop and review existing files before replacing.')
    mode = os.environ.get('MCP_TRANSPORT', installed_mode() if update else 'secure')
    if mode not in ('secure', 'both', 'https'):
        sys.exit('Expected MCP_TRANSPORT=secure, both or https')
    selected = os.environ.get('IPHONE_MODE', 'skydive' if update and (app/'skydive').exists() else 'legacy')
    if outbound and selected!='skydive':
        sys.exit('Outbound requires Skydive')
    if selected not in ('legacy','skydive'):
        sys.exit('Expected IPHONE_MODE=skydive or legacy')
    if selected == 'skydive' and mode == 'secure':
        sys.exit('Signed phone callbacks require MCP_TRANSPORT=https or both')
    agent.parent.mkdir(parents=True,exist_ok=True)
    app.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=app.parent) as tmp:
        stage = Path(tmp)/'service'
        stage.mkdir(mode=0o700)
        (stage/'transport').write_text(mode)
        files = ['secrets/deployment.json','scripts/tunnel-lab.py','target/release/iphone-control']
        if selected == 'skydive':
            runtime = Path(os.environ.get('SKYDIVE_VENV',root/'.refs/venv'))
            if not (runtime/'pyvenv.cfg').is_file():
                sys.exit('Missing dedicated Skydive virtual environment')
            shutil.copytree(runtime,stage/'.refs/venv',symlinks=True,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
            files.extend('delegate/'+f+'.py' for f in ('phone','renew','worker'))
            (stage/'skydive').write_text('1')
            if outbound:
                (stage/'outbound').write_text('1')
            files += ['secrets/'+f for f in ('apns.p8','apns.env','apns-device-token')]
        files += ['secrets/runner-device', 'secrets/owner.sha256']
        if mode != 'https':
            files += ['.refs/tunnel/tunnel-client','secrets/tunnel-key',
                      'secrets/physical-tunnel-id','secrets/tunnel-id']
        if mode != 'secure':
            files += ['.refs/tunnel/cloudflared','secrets/cloudflared.json']
        if (assets/'secrets/apps.json').exists():
            files.append('secrets/apps.json')
        for f in files:
            src, dst = (assets if f.startswith(('secrets/', '.refs/tunnel/')) else root)/f, stage/f
            if src.is_symlink() or not src.is_file() or (f.startswith('secrets/') and src.stat().st_mode & 0o077):
                sys.exit('Missing or unsafe service file: '+f)
            dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(src,dst)
            dst.chmod(0o700 if f.startswith(('target/', '.refs/')) else 0o600)
        if selected == 'skydive':
            # Check the staged runtime and account before unloading the previous service.
            verify=subprocess.run([str(stage/'.refs/venv/bin/python'),'-E','-s','-B','delegate/phone.py'],
                cwd=stage,env={'HOME':str(home)},input=b'begin\n',capture_output=True,timeout=15)
            if verify.returncode or verify.stdout.splitlines()!=[b'ready', b'idle']:
                sys.exit('Skydive preflight failed. Check the runtime and local login.')
        if update:
            import urllib.request, time
            prior=Path(tmp)/'prior'
            def unload():
                subprocess.run(['/bin/launchctl','bootout',job],capture_output=True)
                for _ in range(110):
                    if subprocess.run(['/bin/launchctl','print',job],capture_output=True).returncode:
                        time.sleep(.5)
                        return
                    time.sleep(.2)
                raise RuntimeError('Service did not unload')
            unload()
            try:
                app.rename(prior)
                stage.rename(app)
                ctl('bootstrap',domain,str(agent))
                checks = ['http://127.0.0.1:18775/health']
                if mode != 'secure':
                    checks.append('http://127.0.0.1:18777/ready')
                if mode != 'https':
                    checks.append('http://127.0.0.1:18776/readyz')
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                deadline = time.monotonic()+45
                healthy_since = None
                while time.monotonic() < deadline:
                    time.sleep(.2)
                    try:
                        for url in checks:
                            with opener.open(url,timeout=1) as response:
                                if response.status != 200 or response.url != url:
                                    raise OSError('Unexpected readiness response')
                        if healthy_since is None:
                            healthy_since = time.monotonic()
                        elif time.monotonic()-healthy_since >= 2:
                            print('Updated. Relay and transport ready:',mode)
                            return
                    except OSError:
                        healthy_since = None
                raise RuntimeError('Updated service unavailable')
            except BaseException:
                unload()
                if prior.exists():
                    if app.exists(): app.rename(stage)
                    prior.rename(app)
                ctl('bootstrap',domain,str(agent))
                raise
        stage.rename(app)
    config = dict(Label=label,RunAtLoad=True,KeepAlive=True,ThrottleInterval=15,
                  WorkingDirectory=str(app),EnvironmentVariables={} if outbound else {'PHONE_IP':str(ip)},
                  ProgramArguments=['/usr/bin/python3','-I','-B',str(app/'scripts/tunnel-lab.py'),'--attended-general'],
                  ExitTimeOut=15,ProcessType='Background')
    with agent.open('xb') as out:
        plistlib.dump(config,out)
    ctl('bootstrap',domain,str(agent))


if sys.argv[1:]==['install']:
    install()
elif sys.argv[1:]==['update']:
    install(True)
elif sys.argv[1:]==['stop']:
    ctl('bootout',job)
elif sys.argv[1:]==['start']:
    ctl('bootstrap',domain,str(agent))
elif sys.argv[1:]==['status']:
    proc = subprocess.run(['/bin/launchctl','print',job],capture_output=True,text=True)
    if proc.returncode:
        sys.exit('Service unloaded')
    print('transport =', installed_mode())
    print('tools =', 'skydive' if (app/'skydive').exists() else 'legacy')
    for line in proc.stdout.splitlines():
        if line.strip().startswith(('state =','pid =','last exit code =','runs =')):
            print(line.strip())
else:
    sys.exit('Usage: mac-agent.py install|update|start|stop|status')
