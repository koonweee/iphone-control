"""Offline after scripts/package.py caches are present. No real registrations."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as tmp:
    work = Path(tmp)
    (work / 'plugin').symlink_to(root / 'plugin')
    (work / '.refs').mkdir()
    for schema in ['mcp', 'plugin']:
        path = Path('.refs', schema + '.schema.json')
        (work / path).write_bytes((root / path).read_bytes())
    def build():
        subprocess.run([sys.executable, root / 'scripts/package.py', '--client-id', 'test-client'],
                       cwd=work, check=True, stdout=subprocess.DEVNULL)
        return {p.name: hashlib.sha256(p.read_bytes()).digest() for p in (work/'dist').glob('*.zip')}
    assert build() == build()
    for variant in ['portable', 'chatgpt']:
        with zipfile.ZipFile(work / 'dist' / f'iphone-control-{variant}.zip') as z:
            assert z.testzip() is None
            assert set(z.namelist()) == {'plugin.json', 'mcp.json', 'skills/iphone-control/SKILL.md', 'assets/icon.svg'}
            server = json.loads(z.read('mcp.json'))['mcpServers']['iphone-control']
            if variant == 'portable':
                assert 'extensions' not in server
                continue
            auth = server['extensions']['com.openai']['auth']
            assert auth['client'] == dict(mode='provided',clientId='test-client',tokenEndpointAuthMethod='client_secret_post')
            assert auth['oidcEnabled'] is False
            assert auth['baseScopes'] == ['iphone:control'] and auth['resource'] == server['url']
print('PASS reproducible portable and supplied-client ChatGPT ZIPs')
