"""Onboarding only. Export the sole wired iPhone's app names and IDs."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

os.umask(0o077)
root = Path(__file__).resolve().parents[1]
private = root/'secrets'
private.mkdir(exist_ok=True, mode=0o700)
if private.is_symlink() or private.stat().st_mode & 0o077:
    sys.exit('Require owner-only secrets directory')


def query(*args):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/'result.json'
        result = subprocess.run(['xcrun','devicectl',*args,'-t','20','-j',str(path)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode:
            sys.exit('Check Xcode and the unlocked, trusted USB connection')
        return json.loads(path.read_text())['result']


phones = [d for d in query('list','devices')['devices']
          if d['hardwareProperties']['deviceType']=='iPhone'
          and d['connectionProperties'].get('transportType')=='wired']
if len(phones) != 1:
    sys.exit('Connect exactly one authorized iPhone over USB')
apps = query('device','info','apps','--device',phones[0]['identifier'],
             '--include-default-apps','--include-app-clips')['apps']
rows = [{'name':a.get('name') or '', 'bundle_id':a['bundleIdentifier']} for a in apps]
if not rows:
    sys.exit('Empty result, keeping previous snapshot')
with tempfile.TemporaryDirectory(dir=private) as tmp:
    out = Path(tmp)/'apps.json'
    out.write_text(json.dumps(rows,ensure_ascii=False))
    out.replace(private/'apps.json')
print('Imported',len(rows),'app entries')
