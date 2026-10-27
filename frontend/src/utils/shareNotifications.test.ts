import assert from 'node:assert/strict'
import test from 'node:test'
import type { SharedKnowledgeBase } from '../api/organization'
import { shareNotificationItems, sharedKnowledgeLocation } from './shareNotifications'

const share = (id: string, sharedAt = '2026-10-23T00:00:00Z'): SharedKnowledgeBase => ({
  share_id: id, organization_id: 'project', org_name: '项目', source_tenant_id: 1,
  permission: 'viewer', shared_at: sharedAt,
  knowledge_base: { id: `kb-${id}`, name: '资料', description: '', type: 'document' },
})

test('notifications deduplicate live grants, sort newest first and respect saved read state', () => {
  const newer = share('new', '2026-10-23T12:00:00Z')
  const items = shareNotificationItems([share('old'), newer, newer], ['old', 'withdrawn'])
  assert.deepEqual(items.map(item => [item.share_id, item.read]), [['new', false], ['old', true]])
  assert.deepEqual(shareNotificationItems([], ['old']), [])
})

test('opening a share points to its existing authorized collection, with FAQ compatibility', () => {
  assert.deepEqual(sharedKnowledgeLocation(share('one')), {
    path: '/platform/projects', query: { section: 'team', kb: 'kb-one', project: 'project' },
  })
  const faq = share('faq'); faq.knowledge_base.type = 'faq'
  assert.deepEqual(sharedKnowledgeLocation(faq), {
    path: '/platform/knowledge-bases/kb-faq', query: { from: 'team' },
  })
  const draft = share('draft'); draft.knowledge_base.wiki_config = { research_only: true }
  assert.deepEqual(sharedKnowledgeLocation(draft), {
    path: '/platform/knowledge-bases/kb-draft', query: { tab: 'wiki', from: 'writing' },
  })
})
