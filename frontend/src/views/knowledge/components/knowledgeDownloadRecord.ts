import type { ExportJob } from '@/api/research'
import { formatMessageTimestamp } from '../../../utils/messageTimestamp'

export function downloadRecord(job: ExportJob) {
  const metadata = job.download
  const type = metadata?.mode === 'agent' ? 'Agent 离线资料包'
    : metadata?.mode === 'originals' ? '原始文件 ZIP' : '资料包（类型未记录）'
  const scope = metadata?.scope === 'all' ? '整个知识库'
    : metadata?.scope === 'selected' ? '所选文件'
    : metadata?.scope === 'folder' ? `文件夹：${metadata.folder_path || '目录未记录'}（含子目录）` : '范围未记录'
  const count = metadata?.document_count
  const drafts = metadata?.research_draft_count
  const documents = typeof count === 'number' && Number.isInteger(count) && count >= 0 ? `${count} 份资料` : '数量未记录'
  const countLabel = typeof drafts === 'number' && Number.isInteger(drafts) && drafts > 0
    ? `${documents}，另含 ${drafts} 篇研究稿` : documents
  const completed = job.status === 'ready'
  const time = formatMessageTimestamp(completed ? job.updated_at || job.created_at : job.created_at) || '时间未记录'
  return { type, scope, count: countLabel, time, timeLabel: completed ? '生成时间' : '发起时间' }
}
