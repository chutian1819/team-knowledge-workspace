#!/usr/bin/env python3
"""Check sharing notifications with existing synthetic accounts only; never print credentials."""
import concurrent.futures
import json
from pathlib import Path
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'artifacts/research/ui-simplification-20261023'
BASE = 'http://127.0.0.1:8090/api/v1'


def request(method, path, body=None, actor=None):
    headers = {'Content-Type': 'application/json'}
    if actor:
        headers.update(Authorization='Bearer ' + actor['token'])
        headers['X-Tenant-ID'] = str(actor['tenant'])
    req = urllib.request.Request(BASE + path, method=method, headers=headers,
        data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=45) as response:
        result = json.load(response)
    if result.get('success') is False:
        raise RuntimeError('API rejected ' + method + ' ' + path)
    return result.get('data', result)


def login(account):
    assert account['email'].endswith('@example.invalid'), 'Synthetic accounts only'
    result = request('POST', '/auth/login', {key: account[key] for key in ('email', 'password')})
    tenant = result.get('active_tenant') or result['tenant']
    return {'token': result['token'], 'tenant': tenant.get('id') or tenant['tenant_id'], 'user': result['user']}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    owner = login(json.loads((ROOT / '.research-state.json').read_text())['actors']['owner'])
    recipient = login(json.loads((ROOT / '.research-private/trial-closure-account.json').read_text()))
    assert owner['tenant'] != recipient['tenant']
    run = uuid.uuid4().hex[:8]
    kb = request('POST', '/knowledge-bases', {'name': '验收 · 简洁协作 · ' + run, 'type': 'document',
        'description': '仅用于界面精简与通知验收的合成资料',
        'indexing_strategy': {'vector_enabled': False, 'keyword_enabled': False, 'wiki_enabled': False, 'graph_enabled': False}}, owner)
    org = request('POST', '/organizations', {'name': '验收 · 通知项目 · ' + run}, owner)
    request('POST', '/organizations/join', {'invite_code': org['invite_code']}, recipient)
    shared = request('POST', '/knowledge-bases/' + kb['id'] + '/shares', {'organization_id': org['id'], 'permission': 'viewer'}, owner)
    items = request('GET', '/shared-knowledge-bases', actor=recipient)
    item = next(item for item in items if item['share_id'] == shared['id'])
    assert item['shared_by_user_id'] == owner['user']['id']
    assert item['shared_by_username'] == owner['user']['username']
    assert item['knowledge_base']['id'] == kb['id'] and item['permission'] == 'viewer'
    assert 'api_key' not in item and 'password' not in item
    before = request('GET', '/auth/me', actor=recipient)['user'].get('preferences', {})
    assert shared['id'] not in before.get('read_share_ids', [])
    # Exercise concurrent acknowledgements against real PostgreSQL row locking.
    ids = ['notification-smoke-' + run + '-' + str(i) for i in range(8)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda value: request('PUT', '/auth/me/preferences', {'read_share_ids': [value]}, recipient), ids))
    after = request('GET', '/auth/me', actor=recipient)['user']['preferences']
    assert set(ids).issubset(after['read_share_ids'])
    assert all(after.get(key) == value for key, value in before.items() if key != 'read_share_ids')
    # Acknowledge and withdraw this isolated grant; normal shares are untouched.
    request('PUT', '/auth/me/preferences', {'read_share_ids': [shared['id']]}, recipient)
    assert shared['id'] in request('GET', '/auth/me', actor=recipient)['user']['preferences']['read_share_ids']
    request('DELETE', '/knowledge-bases/' + kb['id'] + '/shares/' + shared['id'], actor=owner)
    assert all(item['share_id'] != shared['id'] for item in request('GET', '/shared-knowledge-bases', actor=recipient))
    # Re-grant creates a fresh unread notification for browser verification.
    current = request('POST', '/knowledge-bases/' + kb['id'] + '/shares', {'organization_id': org['id'], 'permission': 'viewer'}, owner)
    assert current['id'] != shared['id']
    report = {'synthetic_only': True, 'knowledge_base_id': kb['id'], 'organization_id': org['id'], 'share_id': current['id'],
        'checks': {'sharer_and_permission_visible': True, 'concurrent_read_state_preserved': True,
                   'unrelated_preferences_preserved': True, 'read_state_survives_reload': True,
                   'withdrawn_share_disappears': True, 'regrant_is_unread': True}}
    (OUT / 'notification-smoke.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report['checks'], ensure_ascii=False))


if __name__ == '__main__':
    main()
