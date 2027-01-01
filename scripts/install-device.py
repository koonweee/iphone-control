"""Install the dedicated development runner on one trusted USB iPhone. No launch."""
import ipaddress
import json
import os
from pathlib import Path
import plistlib
import secrets
import subprocess
import sys

os.umask(0o077)
os.chdir(Path(__file__).resolve().parents[1])
os.environ.setdefault('DEVELOPER_DIR','/Applications/Xcode.app/Contents/Developer')
app = Path(os.environ.get('RUNNER_APP', '.refs/phone-build/derived-ddi/Build/Products/Debug-iphoneos/Runner.app'))
bid = next(line[11:] for line in Path('secrets/apns.env').read_text().splitlines() if line.startswith('APNS_TOPIC='))
if not bid.endswith('.xctrunner'):
    sys.exit('Invalid APNS_TOPIC')
private = Path('secrets')
if private.stat().st_mode & 0o077:
    sys.exit('Require private secrets directory')
manual = sys.argv[1:] == ['--manual']
if sys.argv[1:] and not manual: sys.exit('Only --manual is supported')
ip = (private/'runner-ip').read_text() if manual else None
if manual and ipaddress.ip_address(ip) not in ipaddress.ip_network('100.64.0.0/10'):
    sys.exit('Require Tailscale IPv4 with no trailing newline')


def device(*args):
    result = subprocess.run(['xcrun','devicectl',*args,'-t','60','-j','-','-q'],
                            stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    if result.returncode:
        import re
        codes = re.findall(rb'0x[0-9A-Fa-f]{8}', result.stdout+result.stderr)
        sys.exit('Device command failed at '+args[1]+' '+str(set(codes)))
    return json.loads(result.stdout)['result']


phones = [d for d in device('list','devices')['devices']
          if d['hardwareProperties']['deviceType']=='iPhone'
          and d['connectionProperties'].get('transportType')=='wired']
if len(phones)!=1:
    sys.exit('Connect exactly one trusted iPhone by USB')
phone = phones[0]
profile = plistlib.loads(subprocess.check_output(['security','cms','-D','-i',app/'embedded.mobileprovision']))
ent = profile['Entitlements']
if (phone['hardwareProperties']['udid'].upper() not in {s.upper() for s in profile['ProvisionedDevices']}
        or not ent['application-identifier'].endswith('.'+bid)
        or ent.get('aps-environment')!='development' or not ent.get('get-task-allow')):
    sys.exit('Check development profile and APNs capability')
subprocess.run(['codesign','--verify','--deep','--strict',app],check=True)
print('Verified signing, device coverage and push profile')
target = ['--device',phone['identifier']]
device('device','info','ddiServices',*target)
device('device','install','app',*target,str(app))
print('Installed iPhone Control')
if not manual:
    print('Open the app and pair with the relay QR. No USB configuration transferred.')
    sys.exit(0)
key = private/'runner-device'
if not key.exists():
    with key.open('x') as out:
        out.write(secrets.token_hex(32))
for source, dest in [('runner-ip','tail-ip'),('apps.json','lab-apps.json'),('runner-device','lab-key')]:
    device('device','copy','to',*target,'--domain-type','appDataContainer',
           '--domain-identifier',bid,'--source',str(private/source),'--destination','Library/'+dest)
print('Transferred private configuration over USB')
