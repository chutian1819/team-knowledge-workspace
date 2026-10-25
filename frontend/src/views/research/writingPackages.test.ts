import assert from 'node:assert/strict'
import test from 'node:test'
import { packageEntryValid, packagePublishEntries, packageRecipientPreview, packageReviewEntry, packageReviewWarnings } from './writingPackages'
import type { WritingRule } from '@/api/research'
const source: WritingRule = { id: 'private-rule', knowledge_base_id: 'private-kb', version: 8, name: '某客户 2026', instruction: 'contact@example.invalid，项目预算 500 万元', template_id: 'brief', status: 'active', source_page_id: 'private-page', source_event_id: 'private-event', source_proposal_id: 'private-proposal', library_name: '私密项目', created_by: 'private-author' }

test('新挑选条目必须重新审阅；发布预览只展示脱敏内容和文种', () => {
  const entry = packageReviewEntry(source)
  assert.equal(entry.reviewed, false)
  entry.name = '  先结论  '; entry.instruction = '  先写结论，再解释依据。  '; entry.reviewed = true
  const preview = packageRecipientPreview([entry])
  assert.deepEqual(preview, [{ name: '先结论', instruction: '先写结论，再解释依据。', template_id: 'brief' }])
  const serialized = JSON.stringify(preview)
  for (const token of ['private-', 'source_', '2026', '500', '@', '私密项目']) assert.ok(!serialized.includes(token))
  assert.equal(source.name, '某客户 2026')
  assert.equal(source.instruction, 'contact@example.invalid，项目预算 500 万元')
})
test('发布请求使用字段白名单，来源只带 ID 与审阅时版本', () => {
  const entry = { ...packageReviewEntry(source), reviewed: true, source_content: '不得发送', source_page_id: '不得发送' }
  const result = packagePublishEntries([entry])
  assert.deepEqual(Object.keys(result[0]).sort(), ['instruction', 'name', 'reviewed', 'source_rule_id', 'source_version'])
  assert.equal(result[0].source_version, 8)
  assert.ok(!JSON.stringify(result).includes('不得发送'))
})
test('校验字节上限与常见敏感线索，提示不等同自动脱敏', () => {
  const entry = packageReviewEntry(source)
  assert.ok(packageEntryValid(entry))
  entry.instruction = '文'.repeat(401); assert.equal(packageEntryValid(entry), false)
  entry.instruction = '短句'; entry.name = ' '; assert.equal(packageEntryValid(entry), false)
  assert.deepEqual(packageReviewWarnings('先给结论，再解释理由。'), [])
  assert.deepEqual(packageReviewWarnings('contact@example.invalid https://private.invalid 13900000000 500万元'), ['邮箱地址', '网址或内部链接', '电话、编号或长数字', '具体数字、日期或金额'])
})
