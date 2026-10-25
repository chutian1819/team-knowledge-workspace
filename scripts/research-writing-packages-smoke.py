#!/usr/bin/env python3
"""Independent writing-package acceptance using labelled synthetic fixtures only.

--fixtures-only prepares private source material for browser acceptance.
State is resumable and does not contain credentials. No real KB is shared.
"""
import argparse
import json
from pathlib import Path
import runpy
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'artifacts/research/writing-packages-20261024'
STATE = ROOT / '.research-private/writing-packages-smoke-state.json'
helper = runpy.run_path(str(ROOT / 'scripts/research-writing-library-smoke.py'))
request, login, BASE = helper['request'], helper['login'], helper['BASE']


def denied(method, path, body, actor, expected):
    try:
        request(method, path, body, actor)
    except urllib.error.HTTPError as error:
        assert error.code == expected, (path, error.code)
        return True
    raise AssertionError('Expected denial: ' + path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixtures-only', action='store_true')
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    state = json.loads(STATE.read_text()) if STATE.exists() else {'run': uuid.uuid4().hex[:8], 'synthetic_only': True}
    def save():
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2))
        STATE.chmod(0o600)
    save()
    owner = login(json.loads((ROOT / '.research-state.json').read_text())['actors']['owner'])
    recipient = login(json.loads((ROOT / '.research-private/trial-closure-account.json').read_text()))
    models = request('GET', '/models?type=KnowledgeQA', actor=recipient)
    available = [m for m in models if m.get('type') == 'KnowledgeQA']
    state['model_id'] = next((m['id'] for m in available if m.get('is_default')), available[0]['id'])
    def ensure(key, method, path, body, actor):
        if key not in state:
            state[key] = request(method, path, body, actor)['id']; save()
        return state[key]
    def library(name):
        return {'name': f'验收 · 独立经验分享 · {name} · {state["run"]}', 'description': '合成验收数据，原稿不共享', 'type': 'document', 'summary_model_id': state['model_id'], 'wiki_config': {'research_only': True, 'synthesis_model_id': state['model_id']}, 'indexing_strategy': {'vector_enabled': False, 'keyword_enabled': False, 'wiki_enabled': True, 'graph_enabled': False}}
    source = ensure('source_kb_id', 'POST', '/knowledge-bases', library('私密原稿'), owner)
    target = ensure('target_kb_id', 'POST', '/knowledge-bases', library('接收者私密任务'), recipient)
    base = f'/knowledgebase/{source}/research'
    target_base = f'/knowledgebase/{target}/research'
    page = ensure('source_page_id', 'POST', base + '/drafts', {'title': '验收 · 不应共享的原稿', 'template_id': 'brief', 'content': '合成私密原稿：客户代号仅内部甲，预算 7812 万元，联系人 internal@example.invalid。', 'source_ids': []}, owner)
    proposal = ensure('source_proposal_id', 'POST', base + f'/drafts/{page}/proposals', {'base_version': 1, 'instruction': '合成内部提示词：调整段落顺序，保留客户代号仅内部甲。', 'content': '合成私密改稿：仅内部甲；先列判断，再解释预算 7812 万元。', 'writing_rule_ids': []}, owner)
    if not state.get('source_accepted'):
        request('POST', base + f'/drafts/{page}/proposals/{proposal}/accept', {}, owner)
        state['source_accepted'] = True; save()
    for key, name in [('source_rule_id', '验收 · 仅内部甲表达偏好'), ('browser_rule_id', '验收 · 项目乙段落方法')]:
        rule_id = ensure(key, 'POST', base + '/writing-rules', {'name': name, 'instruction': '针对合成客户仅内部甲，先列 7812 万元预算判断，再说明原因，咨询 internal@example.invalid。', 'template_id': '', 'source_proposal_id': proposal}, owner)
        if key + '_version' not in state:
            rule = request('POST', base + f'/writing-rules/{rule_id}/decide', {'base_version': 1, 'status': 'active'}, owner)
            state[key + '_version'] = rule['version']; save()
    org = ensure('organization_id', 'POST', '/organizations', {'name': f'验收 · 独立经验团队 · {state["run"]}'}, owner)
    if not state.get('recipient_joined'):
        detail = request('GET', f'/organizations/{org}', actor=owner)
        request('POST', '/organizations/join', {'invite_code': detail['invite_code']}, recipient)
        state['recipient_joined'] = True; save()
    if args.fixtures_only:
        print(json.dumps({'synthetic_fixtures_ready': True, 'run': state['run']}, ensure_ascii=False)); return
    if 'publish_request' not in state:
        state['publish_request'] = {'idempotency_key': str(uuid.uuid4()), 'name': '验收 · 可共享的简报方法', 'description': '只包含审阅后的通用方法', 'organization_id': org, 'confirm_no_source': True, 'entries': [{'source_rule_id': state['source_rule_id'], 'source_version': state['source_rule_id_version'], 'name': '先判断，再说明依据', 'instruction': '先用简短段落表达核心判断，再说明依据；不重复铺垫。', 'reviewed': True}]}; save()
    payload = state['publish_request']
    invalid = json.loads(json.dumps(payload)); invalid['entries'][0]['reviewed'] = False
    checks = {'unreviewed_rejected': denied('POST', '/research/writing-packages', invalid, owner, 400)}
    pack = request('POST', '/research/writing-packages', payload, owner)
    assert pack['id'] == request('POST', '/research/writing-packages', payload, owner)['id']
    state['package_id'] = pack['id']; save()
    checks['publication_retry_idempotent'] = True
    if pack['status'] == 'revoked' and state.get('api_completed'):
        print(json.dumps({'already_completed': True})); return
    catalogue = request('GET', '/research/writing-library', actor=recipient)
    published = next(lib for lib in catalogue if lib.get('package_id') == pack['id'])
    assert len(published['rules']) == 1 and not published['can_edit'] and not published.get('can_manage')
    rule = published['rules'][0]; state['published_rule_id'] = rule['id']; save()
    raw = json.dumps(published, ensure_ascii=False)
    for marker in [source, page, proposal, state['source_rule_id'], state['browser_rule_id'], '仅内部甲', '7812', 'internal@example.invalid', 'source_versions', 'context_event_ids']:
        assert marker not in raw, marker
    assert not any(lib.get('knowledge_base_id') == source for lib in catalogue)
    checks['recipient_sees_only_reviewed_content'] = True
    for suffix in [f'/drafts/{page}', f'/drafts/{page}/proposals', f'/drafts/{page}/writing-events', '/writing-rules']:
        checks['private_' + suffix.rsplit('/', 1)[-1] + '_denied'] = denied('GET', base + suffix, None, recipient, 403)
    source_shares = request('GET', f'/knowledge-bases/{source}/shares', actor=owner)
    assert source_shares['total'] == 0 and not source_shares['shares']
    checks['no_source_kb_share_created'] = True
    checks['recipient_cannot_revoke'] = denied('POST', f'/research/writing-packages/{pack["id"]}/revoke', {'base_version': 1}, recipient, 404)
    if not state.get('original_revoked'):
        request('POST', base + f'/writing-rules/{state["source_rule_id"]}/decide', {'base_version': state['source_rule_id_version'], 'status': 'revoked'}, owner)
        state['original_revoked'] = True; save()
    catalogue = request('GET', '/research/writing-library', actor=recipient)
    assert any(lib.get('package_id') == pack['id'] and lib['rules'][0]['status'] == 'active' for lib in catalogue)
    checks['published_copy_independent_of_original_revocation'] = True
    draft = ensure('target_page_id', 'POST', target_base + '/drafts', {'title': '验收 · 接收者新写作任务', 'template_id': 'brief', 'content': '', 'source_ids': []}, recipient)
    if 'target_proposal_id' not in state:
        result = request('POST', target_base + f'/drafts/{draft}/proposals', {'base_version': 1, 'instruction': '用两句话说明为什么要保留写作版本。不编造事实。', 'model_id': state['model_id'], 'writing_rule_ids': [rule['id']]}, recipient)
        state['target_proposal_id'] = result['id']; save()
    result = next(p for p in request('GET', target_base + f'/drafts/{draft}/proposals', actor=recipient) if p['id'] == state['target_proposal_id'])
    assert result['content'] and result['writing_rules'][0]['package_id'] == pack['id']
    assert '仅内部甲' not in json.dumps(result, ensure_ascii=False)
    checks['recipient_real_model_draft_reuse'] = True
    session = ensure('session_id', 'POST', '/sessions', {'title': '验收 · 独立经验分享 · ' + state['run']}, recipient)
    messages = request('GET', f'/messages/{session}/load?limit=10', actor=recipient)
    if not any(message['role'] == 'assistant' and message.get('content') for message in messages):
        body = {'query': '合成验收：用两句话说明写作为什么需要复盘。', 'summary_model_id': state['model_id'], 'agent_id': 'builtin-quick-answer', 'agent_enabled': False, 'writing_rule_ids': [rule['id']], 'writing_template_id': '', 'disable_title': True}
        req = urllib.request.Request(BASE + f'/knowledge-chat/{session}', method='POST', data=json.dumps(body).encode(), headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + recipient['token'], 'X-Tenant-ID': str(recipient['tenant'])})
        with urllib.request.urlopen(req, timeout=180) as stream:
            stream.read()
        messages = request('GET', f'/messages/{session}/load?limit=10', actor=recipient)
    answer = next(message for message in messages if message['role'] == 'assistant' and message.get('content'))
    assert answer['writing_rules'][0]['package_id'] == pack['id']
    assert '仅内部甲' not in json.dumps(answer, ensure_ascii=False)
    checks['recipient_real_chat_reuse_and_snapshot'] = True
    request('POST', f'/research/writing-packages/{pack["id"]}/revoke', {'base_version': pack['version']}, owner)
    assert all(lib.get('package_id') != pack['id'] for lib in request('GET', '/research/writing-library', actor=recipient))
    checks['withdrawn_package_hidden'] = True
    # Chat intentionally normalizes all invalid/inaccessible selections to 400.
    checks['withdrawal_blocks_chat'] = denied('POST', f'/knowledge-chat/{session}', {'query': '不应生成', 'summary_model_id': state['model_id'], 'agent_id': 'builtin-quick-answer', 'agent_enabled': False, 'writing_rule_ids': [rule['id']]}, recipient, 400)
    checks['withdrawal_blocks_pending_draft_acceptance'] = denied('POST', target_base + f'/drafts/{draft}/proposals/{state["target_proposal_id"]}/accept', {}, recipient, 409)
    history = request('GET', f'/messages/{session}/load?limit=10', actor=recipient)
    assert any(message.get('writing_rules') for message in history)
    checks['history_remains_after_withdrawal'] = True
    state['api_completed'] = True; save()
    report = {key: value for key, value in state.items() if key != 'publish_request'}
    report['checks'] = checks
    (OUT / 'api-smoke.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(checks, ensure_ascii=False))


if __name__ == '__main__':
    main()
