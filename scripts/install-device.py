"""Install the dedicated development runner on one trusted USB iPhone. No launch."""
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys

os.umask(0o077)
os.chdir(Path(__file__).resolve().parents[1])
os.environ.setdefault('DEVELOPER_DIR','/Applications/Xcode.app/Contents/Developer')
app = Path(os.environ.get('RUNNER_APP', '.refs/profile-runner/derived/Build/Products/Debug-iphoneos/Runner.app'))
bid = next(line[11:] for line in Path('secrets/apns.env').read_text().splitlines() if line.startswith('APNS_TOPIC='))
if not bid.endswith('.xctrunner'):
    sys.exit('Invalid APNS_TOPIC')
private = Path('secrets')
if private.stat().st_mode & 0o077:
    sys.exit('Require private secrets directory')
if sys.argv[1:]: sys.exit("Usage: python3 scripts/install-device.py")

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
