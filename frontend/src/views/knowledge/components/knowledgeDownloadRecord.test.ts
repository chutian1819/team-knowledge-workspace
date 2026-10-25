import assert from 'node:assert/strict'
import test from 'node:test'
import { downloadRecord } from './knowledgeDownloadRecord'
import type { ExportJob } from '@/api/research'

const created = new Date(2026, 9, 24, 10, 40).toISOString()
const finished = new Date(2026, 9, 24, 10, 41).toISOString()
const job: ExportJob = { id: 'export', status: 'ready', format: 'zip', created_at: created, updated_at: finished,
  download: { mode: 'agent', scope: 'all', document_count: 41 } }

test('records describe the stored package and its completion time', () => {
  assert.deepEqual(downloadRecord(job), { type: 'Agent 离线资料包', scope: '整个知识库', count: '41 份资料', time: '2026-10-24 10:41', timeLabel: '生成时间' })
})

test('folder paths and selected originals remain distinguishable', () => {
  const folder = downloadRecord({ ...job, download: { mode: 'originals', scope: 'folder', folder_path: '项目资料/子目录', document_count: 2 } })
  assert.equal(folder.type, '原始文件 ZIP'); assert.equal(folder.scope, '文件夹：项目资料/子目录（含子目录）'); assert.equal(folder.count, '2 份资料')
  const selected = downloadRecord({ ...job, download: { mode: 'originals', scope: 'selected', document_count: 3 } })
  assert.equal(selected.scope, '所选文件'); assert.equal(selected.count, '3 份资料')
})

test('pending exports show initiation time and research drafts have a separate count', () => {
  const pending = downloadRecord({ ...job, status: 'processing', download: { ...job.download!, research_draft_count: 2 } })
  assert.equal(pending.timeLabel, '发起时间'); assert.equal(pending.time, '2026-10-24 10:40')
  assert.equal(pending.count, '41 份资料，另含 2 篇研究稿')
})

test('missing or invalid metadata is explicit and never guessed from a ZIP filename', () => {
  const missing = downloadRecord({ id: 'old', status: 'ready', file_name: 'knowledge-all-agent-20261024-000000.zip' })
  assert.equal(missing.type, '资料包（类型未记录）'); assert.equal(missing.scope, '范围未记录')
  assert.equal(missing.count, '数量未记录'); assert.equal(missing.time, '时间未记录')
  const invalid = downloadRecord({ ...job, created_at: 'invalid', updated_at: 'invalid', download: { mode: 'unknown', scope: 'unknown', document_count: -1 } })
  assert.equal(invalid.count, '数量未记录'); assert.equal(invalid.time, '时间未记录')
})
