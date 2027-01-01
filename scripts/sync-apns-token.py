"""Read the paired runner's current APNs token without printing it."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import tempfile

os.umask(0o077)
root = Path(__file__).resolve().parents[1] / 'secrets'
parser = argparse.ArgumentParser()
parser.add_argument('--device', action='store_true')
device = parser.parse_args().device
key = root / ('runner-device' if device else 'runner-sim')
host = (root/'runner-ip').read_text() if device else '127.0.0.1'
if device and ipaddress.ip_address(host) not in ipaddress.ip_network('100.64.0.0/10'):
    raise SystemExit('Require Tailscale IPv4')
if root.stat().st_mode & 0o077 or key.stat().st_mode & 0o077:
    raise SystemExit('Require owner-only secrets directory and runner key')
with socket.create_connection((host,18791),timeout=5) as stream:
    stream.sendall(json.dumps(dict(op='push',key=key.read_text().strip())).encode()+b'\n')
    stream.shutdown(socket.SHUT_WR)
    reply=json.loads(stream.makefile('rb').readline(4096))
token=reply.get('token','')
if reply.get('status')!='registered' or not re.fullmatch('(?:[0-9a-f]{2}){16,256}',token):
    raise SystemExit('No APNs token. Check permission, signing entitlement and registration. File unchanged.')
with tempfile.NamedTemporaryFile(dir=root,mode='w',delete=False) as temp:
    temp.write(token)
os.replace(temp.name,root/('apns-device-token' if device else 'apns-token'))
print('Refreshed private APNs token. Restart the local relay to reload.')
