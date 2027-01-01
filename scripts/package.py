"""Build isolated private distributions. Nothing is uploaded."""
import argparse
import hashlib
import json
import re
import urllib.request
import zipfile
from pathlib import Path
import jsonschema

parser = argparse.ArgumentParser()
parser.add_argument('--skydive', action='store_true')
parser.add_argument('--url')
parser.add_argument('--issuer', default='https://auth.example.invalid/')
parser.add_argument('--client-id', help='Dedicated ChatGPT OAuth public client ID only')
args = parser.parse_args()
slug = 'iphone-skydive' if args.skydive else 'iphone-control'
if not args.url:
    args.url = f'https://{slug}.example.invalid/mcp'
if args.client_id is not None and not re.fullmatch('[A-Za-z0-9_-]{1,64}', args.client_id):
    parser.error('Expected an Auth0 client ID')
for url, suffix in [(args.url, '/mcp'), (args.issuer, '/')]:
    if not re.fullmatch(r'https://[a-z0-9.-]+' + suffix, url):
        parser.error('Expected a canonical HTTPS URL')
root = Path('plugin-skydive' if args.skydive else 'plugin')
out = Path('dist')
out.mkdir(exist_ok=True)
skill = f'skills/{slug}/SKILL.md'
files = {'assets/icon.svg': Path('plugin/assets/icon.svg').read_bytes(), skill: (root / skill).read_bytes()}
schemas = {
    'plugin':'0a4aad95ce337878ad38802ebf0daa3fde76abe3f65400c86bcbb1ec0b3ab883',
    'mcp':'6539175bfcdf43085855183e86da40ea94b166547a72b47ae9a0a390516d3acb'
}
for name, digest in schemas.items():
    path = name + '.json'
    obj = json.loads((root / path).read_text())
    target = f'https://agent-plugins.org/schemas/1.0.0/{name}.schema.json'
    cached = Path('.refs') / (name + '.schema.json')
    schema = cached.read_bytes() if cached.exists() else urllib.request.urlopen(target,timeout=15).read()
    if hashlib.sha256(schema).hexdigest() != digest:
        raise ValueError('Review changed schema for '+name)
    if name == 'mcp':
        server = obj['mcpServers'][slug]
        server['url'] = args.url
    jsonschema.validate(obj,json.loads(schema))
    files[path] = json.dumps(obj,indent=2).encode()


def package(label):
    with zipfile.ZipFile(out / (slug+'-'+label+'.zip'),'w',zipfile.ZIP_DEFLATED) as archive:
        for name,data in files.items():
            entry = zipfile.ZipInfo(name)
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, data)


package('portable')
market = out / ('marketplace-skydive' if args.skydive else 'marketplace')
for name, data in files.items():
    dest = market / 'plugins' / slug / name
    dest.parent.mkdir(parents=True,exist_ok=True)
    dest.write_bytes(data)
listing = market / '.agents/plugins/marketplace.json'
listing.parent.mkdir(parents=True,exist_ok=True)
listing.write_text(json.dumps(dict(name='iphone-skydive' if args.skydive else 'phone-lab',plugins=[dict(name=slug,
    source=dict(source='local',path='./plugins/'+slug),
    policy=dict(installation='AVAILABLE',authentication='ON_INSTALL'),category='Productivity')]),indent=2))
config=json.loads(files['mcp.json'])
config['mcpServers'][slug]['extensions']={'com.openai':{'auth':dict(
    type='oauth', authorizationUrl=args.issuer+'authorize', tokenUrl=args.issuer+'oauth/token',
    client=dict(mode='cimd'), resource=args.url,baseScopes=['iphone:control'])}}
if args.client_id:
    auth = config['mcpServers'][slug]['extensions']['com.openai']['auth']
    auth['client'] = dict(mode='provided', clientId=args.client_id,
                          tokenEndpointAuthMethod='client_secret_post')
    auth['oidcEnabled'] = False
files['mcp.json']=json.dumps(config,indent=2).encode()
package('chatgpt')
print('Built private packages for',args.url)
if '.invalid' in args.url+args.issuer:
    print('Template only. Rebuild with configured --url and --issuer before connecting.')
