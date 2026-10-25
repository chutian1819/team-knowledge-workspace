#!/usr/bin/env python3
"""Prepare a resumable, synthetic end-to-end writing demonstration.

Default: three real model revisions with automatic learning; stop before review.
--complete: use the explicitly reviewed rule edits saved in private state, then
demonstrate personal reuse and independent team sharing. Never shares a source KB.
"""
import argparse
import json
from pathlib import Path
import runpy
import time
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / '.research-private/writing-journey-demo-state.json'
OUT = ROOT / 'artifacts/research/writing-journey-20261024'
helpers = runpy.run_path(str(ROOT / 'scripts/research-writing-library-smoke.py'))
request, login, BASE = helpers['request'], helpers['login'], helpers['BASE']
PROMPTS = [
    '这是一份完全合成的演示简报。先说当前判断，删掉重复介绍背景的开头。保留已有事实和不确定性，不补充外部事实。',
    '把资料已经支持的事实、作者判断、下一步待核实事项分开写。缺少测试结果不能写成已验证；删除冗余表达。',
    '给忙碌的读者看。先用一句话给出核心判断，再用短段落解释依据。每段一个重点，删除重复铺垫，保留适用边界和待核实事项。',
]
INITIAL = '''# 演示项目青禾 · 周度简报（全部为合成数据）

本周我们围绕演示项目青禾做了很多讨论。这个项目需要进一步讨论，也有很多需要进一步核实的地方。在项目背景、开展方式和后续安排方面，团队进行了初步交流。

演示项目青禾计划开展试点。内部预算上限暂记为 240 万元，但尚未形成预算明细。合成联系人为 demo-owner@example.invalid。现有材料仅为访谈记录，尚无完整测试方案和测试结果。

团队正在讨论是否扩大投入。目前仍需要核实测试条件、预算依据和试点完成标准。尚不能把访谈意见当成验证结论。

我们认为需要先讨论验证条件，再讨论扩大投入。还有一些需要进一步讨论和核实的事项，后续会继续整理。
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--complete', action='store_true')
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    state = json.loads(STATE.read_text()) if STATE.exists() else {'run': uuid.uuid4().hex[:8], 'synthetic_only': True, 'rounds': []}
    def save():
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2)); STATE.chmod(0o600)
    def ensure(key, method, path, body, actor):
        if key not in state:
            state[key] = request(method, path, body, actor)['id']; save()
        return state[key]
    owner = login(json.loads((ROOT / '.research-state.json').read_text())['actors']['owner'])
    recipient = login(json.loads((ROOT / '.research-private/trial-closure-account.json').read_text()))
    models = request('GET', '/models?type=KnowledgeQA', actor=owner)
    state.setdefault('model_id', next((m['id'] for m in models if m.get('is_default')), models[0]['id'])); save()
    def kb(name):
        return {'name': f'演示 · 写作成长完整链路 · {name} · {state["run"]}', 'type': 'document', 'description': '仅包含合成演示内容，原稿不共享', 'summary_model_id': state['model_id'], 'wiki_config': {'research_only': True, 'synthesis_model_id': state['model_id']}, 'indexing_strategy': {'vector_enabled': False, 'keyword_enabled': False, 'wiki_enabled': True, 'graph_enabled': False}}
    source = ensure('source_kb_id', 'POST', '/knowledge-bases', kb('作者私密文稿'), owner)
    target = ensure('recipient_kb_id', 'POST', '/knowledge-bases', kb('接收者的新任务'), recipient)
    base = f'/knowledgebase/{source}/research'
    page = ensure('source_page_id', 'POST', base + '/drafts', {'title': '演示 · 青禾项目简报 · 三轮改稿', 'template_id': 'brief', 'content': INITIAL, 'source_ids': []}, owner)
    draft_path = base + '/drafts/' + page
    if not state.get('learning_enabled'):
        request('POST', draft_path + '/writing-learning', {'enabled': True, 'model_id': state['model_id']}, owner)
        state['learning_enabled'] = True; save()
    for index, prompt in enumerate(PROMPTS):
        if len(state['rounds']) <= index:
            draft = request('GET', draft_path, actor=owner)
            proposal = request('POST', draft_path + '/proposals', {'base_version': draft['version'], 'instruction': prompt, 'model_id': state['model_id'], 'writing_rule_ids': []}, owner)
            state['rounds'].append({'proposal_id': proposal['id'], 'instruction': prompt, 'base_version': draft['version']}); save()
        item = state['rounds'][index]
        if not item.get('accepted'):
            proposals = request('GET', draft_path + '/proposals', actor=owner)
            if next(p for p in proposals if p['id'] == item['proposal_id'])['status'] != 'accepted':
                request('POST', draft_path + '/proposals/' + item['proposal_id'] + '/accept', {}, owner)
            item['accepted'] = True; save()
        if not item.get('learning_event_id'):
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline:
                events = request('GET', draft_path + '/writing-events', actor=owner)
                event = next((e for e in events if e['kind'] == 'accept' and e.get('proposal_id') == item['proposal_id']), None)
                if event and event.get('learning_status') == 'completed':
                    item['learning_event_id'] = event['id']; save(); break
                if event and event.get('learning_status') == 'failed':
                    raise RuntimeError('Learning failed; inspect this synthetic draft in Writing records and learning')
                time.sleep(2)
            assert item.get('learning_event_id'), 'Automatic learning did not complete before deadline'
        print(json.dumps({'round': index + 1, 'real_revision_accepted': True, 'automatic_learning_completed': True}), flush=True)
    candidates = request('GET', base + '/writing-rules', actor=owner)
    (OUT / 'learning-candidates.json').write_text(json.dumps(candidates, ensure_ascii=False, indent=2))
    if not args.complete:
        assert all(rule['status'] == 'candidate' for rule in candidates)
        print(json.dumps({'review_required': True, 'candidates': len(candidates)}, ensure_ascii=False)); return
    reviewed = state.get('reviewed_rules')
    assert reviewed, 'Inspect learning-candidates.json, then save explicit reviewed_rules in private state before --complete'
    approved = []
    for entry in reviewed:
        rule = next(r for r in candidates if r['id'] == entry['id'])
        if rule['status'] == 'candidate':
            rule = request('POST', base + '/writing-rules/' + rule['id'] + '/decide', {'base_version': rule['version'], 'status': 'active', 'name': entry['name'], 'instruction': entry['instruction']}, owner)
        assert rule['status'] == 'active' and rule['name'] == entry['name'] and rule['instruction'] == entry['instruction']
        approved.append(rule)
    state['confirmed_rule_ids'] = [r['id'] for r in approved]; save()
    def generate_draft(prefix, kb_id, actor, rule_ids):
        path = f'/knowledgebase/{kb_id}/research'
        draft = ensure(prefix + '_draft_id', 'POST', path + '/drafts', {'title': '演示 · 新主题：知识分享活动方案 · ' + prefix, 'template_id': 'brief', 'content': '', 'source_ids': []}, actor)
        if prefix + '_proposal_id' not in state:
            proposal = request('POST', path + '/drafts/' + draft + '/proposals', {'base_version': 1, 'instruction': '请用两个短段落提出一次内部知识分享活动的安排思路。只给通用建议，人数、日期、场地尚未确定，明确待核实，不编造事实。', 'model_id': state['model_id'], 'writing_rule_ids': rule_ids}, actor)
            state[prefix + '_proposal_id'] = proposal['id']; save()
        proposal = next(p for p in request('GET', path + '/drafts/' + draft + '/proposals', actor=actor) if p['id'] == state[prefix + '_proposal_id'])
        assert proposal['content'] and [r['id'] for r in proposal['writing_rules']] == rule_ids
        return proposal
    own = generate_draft('author_reuse', source, owner, state['confirmed_rule_ids'])
    org = ensure('organization_id', 'POST', '/organizations', {'name': '演示 · 写作方法共创团队 · ' + state['run']}, owner)
    if not state.get('recipient_joined'):
        detail = request('GET', '/organizations/' + org, actor=owner)
        request('POST', '/organizations/join', {'invite_code': detail['invite_code']}, recipient)
        state['recipient_joined'] = True; save()
    state.setdefault('package_id', str(uuid.uuid4())); save()
    payload = {'idempotency_key': state['package_id'], 'organization_id': org, 'name': '演示 · 团队简报的表达与审阅方法', 'description': '从多轮改稿中沉淀，经审阅脱敏后独立分享的通用方法。', 'confirm_no_source': True, 'entries': [{'source_rule_id': r['id'], 'source_version': r['version'], 'name': r['name'], 'instruction': r['instruction'], 'reviewed': True} for r in approved]}
    request('POST', '/research/writing-packages', payload, owner)
    package = next(p for p in request('GET', '/research/writing-library', actor=recipient) if p.get('package_id') == state['package_id'])
    state['shared_rule_ids'] = [r['id'] for r in package['rules']]; save()
    received = generate_draft('recipient_reuse', target, recipient, state['shared_rule_ids'])
    session = ensure('recipient_session_id', 'POST', '/sessions', {'title': '演示 · 团队经验在新对话中复用 · ' + state['run']}, recipient)
    messages = request('GET', f'/messages/{session}/load?limit=10', actor=recipient)
    if not any(m['role'] == 'assistant' and m.get('content') for m in messages):
        body = {'query': '请用两个短段落说明调研提纲如何区分已知信息和待核实问题。只讨论通用方法。', 'summary_model_id': state['model_id'], 'agent_id': 'builtin-quick-answer', 'agent_enabled': False, 'writing_rule_ids': state['shared_rule_ids'], 'writing_template_id': approved[0]['template_id'], 'disable_title': True}
        req = urllib.request.Request(BASE + f'/knowledge-chat/{session}', method='POST', data=json.dumps(body).encode(), headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + recipient['token'], 'X-Tenant-ID': str(recipient['tenant'])})
        with urllib.request.urlopen(req, timeout=180) as response: response.read()
        messages = request('GET', f'/messages/{session}/load?limit=10', actor=recipient)
    answer = next(m for m in messages if m['role'] == 'assistant' and m.get('content'))
    assert all(r.get('package_id') == state['package_id'] for r in answer['writing_rules'])
    private_markers = ['青禾', '240', 'demo-owner@example.invalid', source, page] + state['confirmed_rule_ids']
    recipient_data = json.dumps([package, received, answer], ensure_ascii=False)
    assert not any(marker in recipient_data for marker in private_markers)
    shares = request('GET', '/knowledge-bases/' + source + '/shares', actor=owner)
    assert shares['total'] == 0
    try:
        request('GET', draft_path, actor=recipient)
        raise AssertionError('Recipient unexpectedly accessed private source')
    except urllib.error.HTTPError as error:
        assert error.code == 403
    state['completed'] = True; save()
    report = {key: value for key, value in state.items() if key != 'reviewed_rules'}
    report['checks'] = {'three_real_revision_rounds': True, 'automatic_learning_after_each_round': True, 'candidates_required_review': True, 'reviewed_methods_reused_in_new_author_task': True, 'independent_package_published': True, 'recipient_new_chat_and_new_draft_reuse': True, 'recipient_received_no_private_source_content_or_ids': True, 'source_kb_not_shared': True, 'private_original_access_denied': True}
    report['reviewed_methods'] = [{'name': r['name'], 'instruction': r['instruction']} for r in approved]
    (OUT / 'live-demo.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report['checks'], ensure_ascii=False))


if __name__ == '__main__':
    main()
