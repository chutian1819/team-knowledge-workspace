#!/usr/bin/env python3
"""Verify writing-library reuse with existing synthetic accounts and a real model.
Creates only clearly labelled acceptance fixtures. Never prints credentials.
"""
import json
import time
import runpy
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'artifacts/research/writing-library-20261023'
helpers = runpy.run_path(str(ROOT / 'scripts/research-ui-simplification-smoke.py'))
login, BASE = helpers['login'], helpers['BASE']

def request(method, path, body=None, actor=None):
    headers = {'Content-Type': 'application/json'}
    if actor:
        headers.update(Authorization='Bearer ' + actor['token'])
        headers['X-Tenant-ID'] = str(actor['tenant'])
    req = urllib.request.Request(BASE + path, method=method, headers=headers, data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=180) as response:
        result = json.load(response)
    if result.get('success') is False:
        raise RuntimeError('API rejected ' + method + ' ' + path)
    return result.get('data', result)



def denied(method, path, body, actor):
    try:
        request(method, path, body, actor)
    except urllib.error.HTTPError as error:
        assert error.code in (400, 403, 404, 409), error.code
        return True
    raise AssertionError('Expected rejection: ' + path)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    owner = login(json.loads((ROOT / '.research-state.json').read_text())['actors']['owner'])
    recipient = login(json.loads((ROOT / '.research-private/trial-closure-account.json').read_text()))
    run = uuid.uuid4().hex[:8]
    models = request('GET', '/models?type=KnowledgeQA', actor=owner)
    if isinstance(models, dict):
        models = models.get('models', models.get('data', []))
    available = [m for m in models if m.get('type') == 'KnowledgeQA' and m.get('credentials', {}).get('api_key', {}).get('configured', True)]
    assert available, 'A real configured chat model is required'
    model = next((m for m in available if m.get('is_default')), available[0])['id']
    def create_library(name, actor):
        return request('POST', '/knowledge-bases', {
            'name': f'验收 · 写作经验库 · {name} · {run}', 'type': 'document',
            'description': '仅用于写作经验跨任务复用验收的合成资料集',
            'summary_model_id': model,
            'wiki_config': {'research_only': True, 'synthesis_model_id': model},
            'indexing_strategy': {'vector_enabled': False, 'keyword_enabled': False, 'wiki_enabled': True, 'graph_enabled': False}}, actor)
    library = create_library('来源', owner)
    target = create_library('新任务', owner)
    base = f"/knowledgebase/{library['id']}/research"
    target_base = f"/knowledgebase/{target['id']}/research"
    rule = request('POST', base + '/writing-rules', {'name': '验收 · 先结论再理由', 'instruction': '先用一小段直接给出结论，再用一小段解释理由，避免重复铺垫。', 'template_id': ''}, owner)
    page = request('POST', target_base + '/drafts', {'title': '验收 · 跨资料集经验复用 · 合成', 'template_id': 'brief', 'content': '这是一份合成写作样稿。', 'source_ids': []}, owner)
    proposal_body = {'base_version': page['version'], 'instruction': '用不超过 100 字说明保留修改版本的价值，不添加未经核实的事实。', 'model_id': model, 'writing_rule_ids': [rule['id']]}
    checks = {'candidate_rejected': denied('POST', target_base + f"/drafts/{page['id']}/proposals", proposal_body, owner)}
    rule = request('POST', base + f"/writing-rules/{rule['id']}/decide", {'base_version': rule['version'], 'status': 'active'}, owner)
    proposal = request('POST', target_base + f"/drafts/{page['id']}/proposals", proposal_body, owner)
    assert proposal['writing_rules'][0]['knowledge_base_id'] == library['id']
    assert proposal['writing_rules'][0]['version'] == rule['version']
    assert proposal['content']
    checks['real_model_cross_library_proposal'] = True
    # Accept a real model proposal with automatic learning enabled. Candidates
    # remain unapproved; no test code changes their status behind the UI.
    draft_path = target_base + f"/drafts/{page['id']}"
    request('POST', draft_path + '/writing-learning', {'enabled': True, 'model_id': model}, owner)
    request('POST', draft_path + f"/proposals/{proposal['id']}/accept", {}, owner)
    deadline = time.monotonic() + 180
    learned = None
    while time.monotonic() < deadline:
        activity = request('GET', draft_path + '/writing-events', actor=owner)
        learned = next((item for item in activity if item['kind'] == 'accept'), None)
        if learned and learned.get('learning_status') in ('completed', 'failed'):
            break
        time.sleep(2)
    assert learned and learned.get('learning_status') == 'completed', 'Automatic learning did not complete'
    inferred = request('GET', target_base + '/writing-rules', actor=owner)
    assert all(item['status'] == 'candidate' for item in inferred), 'Extraction must not approve its own candidates'
    checks['real_automatic_learning_completed'] = True
    checks['inferred_candidates_require_review'] = True
    request('POST', draft_path + '/writing-learning', {'enabled': False, 'model_id': model}, owner)
    checks['private_library_hidden'] = all(item['knowledge_base_id'] != library['id'] for item in request('GET', '/research/writing-library', actor=recipient))
    org = request('POST', '/organizations', {'name': '验收 · 写作经验共享 · ' + run}, owner)
    request('POST', '/organizations/join', {'invite_code': org['invite_code']}, recipient)
    share = request('POST', f"/knowledge-bases/{library['id']}/shares", {'organization_id': org['id'], 'permission': 'viewer'}, owner)
    catalogue = request('GET', '/research/writing-library', actor=recipient)
    shared = next(item for item in catalogue if item['knowledge_base_id'] == library['id'])
    assert shared['shared'] and not shared['can_edit'] and any(item['id'] == rule['id'] for item in shared['rules'])
    checks['shared_library_visible_readonly'] = True
    checks['shared_viewer_cannot_approve'] = denied('POST', base + f"/writing-rules/{rule['id']}/decide", {'base_version': rule['version'], 'status': 'revoked'}, recipient)
    session = request('POST', '/sessions', {'title': '验收 · 新对话选用写作经验 · ' + run}, owner)
    body = {'query': '用不超过 80 字解释为什么写作要保留修改版本。', 'agent_id': 'builtin-quick-answer', 'agent_enabled': False, 'summary_model_id': model, 'writing_rule_ids': [rule['id']], 'writing_template_id': '', 'channel': 'web', 'disable_title': True}
    req = urllib.request.Request(BASE + f"/knowledge-chat/{session['id']}", method='POST', data=json.dumps(body).encode(), headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + owner['token'], 'X-Tenant-ID': str(owner['tenant'])})
    with urllib.request.urlopen(req, timeout=180) as response:
        stream = response.read().decode()
    messages = request('GET', f"/messages/{session['id']}/load?limit=10", actor=owner)
    if isinstance(messages, dict):
        messages = messages.get('messages', messages.get('data', []))
    answer = next(item for item in messages if item['role'] == 'assistant')
    assert answer.get('content'), 'Real chat did not produce an answer'
    assert answer['writing_rules'][0]['id'] == rule['id']
    saved = request('GET', f"/sessions/{session['id']}", actor=owner)['last_request_state']
    assert saved['writing_rule_ids'] == [rule['id']]
    checks['real_chat_snapshot_and_selection'] = True
    request('DELETE', f"/knowledge-bases/{library['id']}/shares/{share['id']}", actor=owner)
    checks['withdrawn_share_disappears'] = all(item['knowledge_base_id'] != library['id'] for item in request('GET', '/research/writing-library', actor=recipient))
    # Leave the general active fixture available for browser checks; revoke a separate rule.
    rev = request('POST', base + '/writing-rules', {'name': '验收 · 撤销检查', 'instruction': '使用短句。', 'template_id': ''}, owner)
    rev = request('POST', base + f"/writing-rules/{rev['id']}/decide", {'base_version': rev['version'], 'status': 'active'}, owner)
    request('POST', base + f"/writing-rules/{rev['id']}/decide", {'base_version': rev['version'], 'status': 'revoked'}, owner)
    body['writing_rule_ids'] = [rev['id']]
    checks['revoked_rule_rejected_in_chat'] = denied('POST', f"/knowledge-chat/{session['id']}", body, owner)
    # Re-share only these synthetic records for the existing browser test account.
    share = request('POST', f"/knowledge-bases/{library['id']}/shares", {'organization_id': org['id'], 'permission': 'viewer'}, owner)
    request('POST', f"/knowledge-bases/{target['id']}/shares", {'organization_id': org['id'], 'permission': 'viewer'}, owner)
    report = {'synthetic_only': True, 'library_id': library['id'], 'target_id': target['id'], 'rule_id': rule['id'], 'draft_id': page['id'], 'session_id': session['id'], 'proposal_id': proposal['id'], 'learned_candidate_count': len(inferred), 'learning_event_id': learned['id'], 'checks': checks}
    (OUT / 'api-smoke.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(checks, ensure_ascii=False))


if __name__ == '__main__':
    main()
