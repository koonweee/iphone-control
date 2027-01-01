"""Verify discovery and fail-closed behavior against a loopback Auth0-mode mock."""
import json
import urllib.request
import urllib.error

url = 'http://127.0.0.1:18768'
meta = json.load(urllib.request.urlopen(url + '/.well-known/oauth-protected-resource/mcp'))
assert meta['resource'] == 'https://relay.invalid/mcp'
assert meta['authorization_servers'] == ['https://issuer.invalid/']
assert meta['scopes_supported'] == ['iphone:control']
try:
    urllib.request.urlopen(urllib.request.Request(url+'/mcp', data=b'{}',headers={'Host':'relay.invalid'}))
    raise AssertionError('Unprotected')
except urllib.error.HTTPError as e:
    assert e.code == 401
    assert 'https://relay.invalid/.well-known/oauth-protected-resource/mcp' in e.headers['WWW-Authenticate']
print('OAuth discovery and challenge passed')
