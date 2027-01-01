"""Use only with a disposable mock instance."""
import base64
import json
import os
import time
import urllib.request
import urllib.error
from pathlib import Path

url = 'http://127.0.0.1:' + os.getenv('PORT', '8765') + '/mcp'
token = Path(os.getenv('TOKEN_FILE','secrets/token')).read_text().strip()


def rpc(method, params, auth=token, extra=None):
    headers = {'Authorization': 'Bearer ' + auth, 'Accept': 'application/json, text/event-stream',
               'Content-Type': 'application/json', **(extra or {})}
    body = dict(jsonrpc='2.0', method=method, params=params)
    if not method.startswith('notifications/'):
        body['id'] = 1
    req = urllib.request.Request(url, json.dumps(body).encode(), headers)
    with urllib.request.urlopen(req, timeout=35) as r:
        data = r.read()
    if not data:
        return
    response = json.loads(data)
    assert 'result' in response, str(response.get('error'))[:180]
    return response['result']


def call(name, fail=False, recover_capture=False, metadata=None, history=None, **args):
    start = time.perf_counter()
    r = rpc('tools/call', dict(name='iphone_' + name, arguments=args))
    blocks = r['content']
    text = blocks[0]['text']
    if recover_capture and r.get('isError') and text.startswith('Action sent. Observe again'):
        print('Transition interrupted capture, observing once')
        return call('observe', session_id=args['session_id'])
    assert bool(r.get('isError')) == fail, (name, text[:100])
    if len(blocks) == 1:
        return text
    meta = json.loads(text)
    if metadata is not None: metadata.update(meta)
    assert meta['backend'] == os.getenv('EXPECTED_BACKEND', 'mock')
    image = blocks[1]
    assert image['type'] == 'image' and image['mimeType'] in ['image/jpeg','image/png']
    if 'scan' in meta:
        previews = blocks[2:]
        assert len(previews)==2*meta['scan']['scrolls']
        for i in range(0,len(previews),2):
            page = json.loads(previews[i]['text'])
            assert page['historical_page']==i//2 and page['interactive'] is False
            assert 'observation_id' not in page and 'session_id' not in page
            assert page['visible']['status']=='ok'
            if history is not None: history.append(page['visible'])
            assert base64.b64decode(previews[i+1]['data'],validate=True).startswith(b'\xff\xd8')
    raw = base64.b64decode(image['data'], validate=True)
    assert len(raw) == meta['bytes'] and raw.startswith((b'\xff\xd8',b'\x89PNG'))
    print(name, round((time.perf_counter()-start)*1000, 1), 'ms', meta['image_px'], len(raw), 'bytes', meta.get('screenshot_rpc_decode_ms'), 'ms capture', meta['processing_ms'], 'ms encode/resize')
    if os.getenv('SHOW_MOCK'):
        print(image['data'])
    return {k: meta[k] for k in ['session_id','observation_id']}


def init():
    for auth, headers in [('bad', {}), (token, {'Origin':'https://evil.invalid'}), (token, {'Host':'evil.invalid'})]:
        try:
            rpc('tools/list', {}, auth, headers)
            raise AssertionError('unexpected access')
        except urllib.error.HTTPError as e:
            assert e.code in (400,401,403,421), e.code
    r = rpc('initialize', dict(protocolVersion='2025-11-25', capabilities={}, clientInfo=dict(name='test',version='1')))
    print('Negotiated',r['protocolVersion'])
    rpc('notifications/initialized', {})
    tools = rpc('tools/list', {})['tools']
    assert len(tools)==5
    start = next(t for t in tools if t['name']=='iphone_start')
    for hint in [start['description'], start['inputSchema']['properties']['agent_color']['description']]:
        assert all(word in hint for word in ('profile', 'chat bubble', '#RRGGBB'))
    act = next(t for t in tools if t['name']=='iphone_act')
    def variants(value):
        if isinstance(value, dict):
            tag=value.get('properties',{}).get('type',{})
            if 'const' in tag:
                yield tag['const'], value['properties']
            for part in value.values():
                yield from variants(part)
        if isinstance(value,list):
            for part in value:
                yield from variants(part)
    actions=dict(variants(act['inputSchema']))
    assert set(actions)==set('tap double_tap long_press drag swipe scroll scan type launch terminate home wait'.split()), set(actions)
    assert set(actions['scan'])=={'type','direction','max_scrolls'}
    assert 'mode' in actions['tap'] and 'native' in str(act['inputSchema'])
    for t in tools:
        assert t['annotations']['readOnlyHint'] == (t['name'] in ['iphone_observe','iphone_accessibility'])


if __name__ == '__main__':
    init()
    pages=[json.loads(call('observe',apps_page=n)) for n in [1,2,3]]
    assert [len(r['apps']) for r in pages]==[100,100,5]
    assert [r['next_page'] for r in pages]==[2,3,None]
    assert len({a['bundle_id'] for r in pages for a in r['apps']})==205
    assert 'bundle ID' in call('start', app='Unrecognized', fail=True)
    meta = {}
    a = call('start', app=pages[0]['apps'][0]['bundle_id'], destination='origin',metadata=meta)
    assert meta['inventory']==pages[0] and meta['visible']['items']
    scan = dict(type='scan',direction='down',max_scrolls=3)
    history=[]
    b = call('act',**a,actions=[scan],metadata=meta,history=history)
    assert 'Stale' in call('act',**a,actions=[scan],fail=True)
    assert meta['scan']['reason']=='no_visible_progress' and meta['scan']['scrolls']==1
    assert meta['scan']['no_visible_progress'] and history==[meta['visible']]
    assert 'candidates' not in meta['scan']
    call('act',**b,actions=[scan],view=dict(crop=[0,0,500,500]),fail=True)
    b = call('observe',session_id=b['session_id'])
    for actions in ([scan,dict(type='home')],[dict(scan,max_scrolls=7)],[dict(scan,max_scrolls=0)],
                    [dict(type='tap',x=0,y=0,mode='native'),dict(type='wait',ms=1)]):
        call('act',**b,actions=actions,fail=True)
        b = call('observe',session_id=b['session_id'])
    call('finish',session_id=a['session_id'])
    target = 'org.example.lifecycle'
    a = call('start', app=target)
    sid = dict(session_id=a['session_id'])
    try:
        close = dict(type='terminate',app=target)
        call('act',**a,actions=[dict(close,app='org.example.wrong')],fail=True)
        a = call('observe',**sid)
        call('act',**a,actions=[close,dict(type='home')],fail=True)
        a = call('observe',**sid)
        b = call('act',**a,metadata=meta,actions=[close])
        assert meta['screen_points']['app']=='org.example.home'
        launch = dict(type='launch',app=target)
        assert 'Stale' in call('act',**a,actions=[launch],fail=True)
        call('act',**b,metadata=meta,actions=[launch])
        assert meta['screen_points']['app']==target
    finally:
        call('finish',**sid,destination='current')
    a = call('start', app='org.example.initial')
    sid = dict(session_id=a['session_id'])
    try:
        assert 'busy' in call('start', fail=True)
        call('observe', session_id='invalid', fail=True)
        short = dict(type='wait',ms=1)
        call('act', **a, actions=[short]*11, fail=True)
        a = call('act', **a, actions=[short]*10)
        call('act', **a, actions=[dict(type='wait',ms=10001)], fail=True)
        a = call('observe', **sid)
        call('act', **a, actions=[dict(type='tap',x=1001,y=0)], fail=True)
        a = call('observe', **sid)
        original = call('accessibility', **sid)
        tap = dict(type='tap', x=698, y=687)
        miss = {}
        a = call('act', **a, metadata=miss, actions=[dict(type='tap',x=5,y=5),tap])
        assert miss['same_image_as_previous'] and miss['warning'] and miss['actions_sent'] == 1
        assert miss['action_feedback'] == [dict(screen_changed=False,touch_may_be_dropped=True)]
        hit = {}
        b = call('act', **a, metadata=hit, actions=[dict(tap,mode='native')])
        assert not hit['same_image_as_previous'] and 'warning' not in hit
        assert original != call('accessibility', **sid, filter='Toggle')
        assert 'Stale' in call('act', **a, actions=[tap], fail=True)
        assert 'Ambiguous' in call('act', **b, actions=[dict(type='type',text='mock:disconnect')], fail=True)
        call('act', **b, actions=[tap], fail=True)
        c = call('observe', **sid, view=dict(crop=[500,500,1000,1000],full_resolution=True))
        d = call('act', **c, actions=[dict(type='launch',app='org.example.fixture')])
        e = call('act', **d, actions=[dict(type='launch',app='com.apple.Preferences')])
        call('act', **e, actions=[dict(type='launch',app='https://example.invalid')], fail=True)
    finally:
        call('finish', **sid, destination='current')
    call('observe', **sid, fail=True)
    a = call('start', app='org.example.other')
    call('finish',session_id=a['session_id'],destination='org.example.initial')
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    gate = Barrier(4)
    def contender(_):
        gate.wait(timeout=5)
        result = rpc('tools/call', dict(name='iphone_start', arguments={}))
        message = result['content'][0]['text']
        if result.get('isError'):
            assert 'busy' in message
            return None
        return json.loads(message)['session_id']
    with ThreadPoolExecutor(max_workers=4) as pool:
        winners = list(filter(None, pool.map(contender,range(4))))
    assert len(winners) == 1
    call('finish',session_id=winners[0],destination='current')
    print('PASS including concurrent acquisition')
