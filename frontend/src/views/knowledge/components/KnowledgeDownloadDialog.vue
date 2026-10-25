<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { listKnowledgeFolders, type KnowledgeFolderNode } from '@/api/knowledge-base'
import { exportProjectAssets, listExports, getDraftExport, downloadDraftExport, downloadBlob, type ExportJob, type KnowledgeDownloadOptions } from '@/api/research'
import { downloadRecord } from './knowledgeDownloadRecord'

const props = defineProps<{ visible: boolean; kbId: string; ids?: string[]; folderPath?: string }>()
const emit = defineEmits<{ (e: 'update:visible', value: boolean): void }>()
const scope = ref<KnowledgeDownloadOptions['scope']>('all')
const mode = ref<KnowledgeDownloadOptions['mode']>('agent')
const folder = ref('')
const folders = ref<{ label: string; value: string }[]>([])
const jobs = ref<ExportJob[]>([])
const submitting = ref(false)
const downloading = ref('')
const loading = ref(false)
const error = ref('')
let generation = 0
let timer: ReturnType<typeof setTimeout> | undefined
const ready = computed(() => !loading.value && !submitting.value && (scope.value !== 'selected' || (props.ids?.length || 0) > 0) && (scope.value !== 'folder' || !!folder.value))
const statusLabel = (status: string) => ({ queued: '排队中', processing: '正在打包', ready: '可下载', failed: '打包失败' }[status] || status)
function message(err: unknown) { return err && typeof err === 'object' && 'message' in err && typeof err.message === 'string' ? err.message : '下载操作失败，请重试' }
function flatten(nodes: KnowledgeFolderNode[]): { label: string; value: string }[] {
  return nodes.flatMap(node => [{ label: `${node.path}（${node.total_count} 份）`, value: node.path }, ...flatten(node.children || [])])
}
function schedule(token: number) {
  clearTimeout(timer)
  if (token === generation && props.visible && jobs.value.some(job => ['queued', 'processing'].includes(job.status))) timer = setTimeout(() => void refresh(token), 3000)
}
async function refresh(token = generation) {
  try {
    const result = await listExports(props.kbId)
    if (token !== generation) return
    jobs.value = (result.data || []).filter(job => job.format === 'zip')
    schedule(token)
  } catch (err) { if (token === generation) error.value = message(err) }
}
watch(() => [props.visible, props.kbId] as const, async ([visible]) => {
  const token = ++generation
  clearTimeout(timer)
  jobs.value = []; folders.value = []; error.value = ''; submitting.value = false; downloading.value = ''; loading.value = false
  if (!visible || !props.kbId) return
  scope.value = props.ids?.length ? 'selected' : props.folderPath ? 'folder' : 'all'
  folder.value = props.folderPath || ''; mode.value = 'agent'; loading.value = true
  const results = await Promise.allSettled([listKnowledgeFolders(props.kbId), listExports(props.kbId)])
  if (token !== generation) return
  if (results[0].status === 'fulfilled') folders.value = flatten(results[0].value.data?.folders || [])
  if (results[1].status === 'fulfilled') jobs.value = (results[1].value.data || []).filter(job => job.format === 'zip')
  for (const result of results) if (result.status === 'rejected') error.value = message(result.reason)
  loading.value = false; schedule(token)
}, { immediate: true })
async function create() {
  if (!ready.value) return
  const token = generation; const kb = props.kbId
  const options: KnowledgeDownloadOptions = { scope: scope.value, mode: mode.value }
  if (scope.value === 'selected') options.ids = [...(props.ids || [])]
  if (scope.value === 'folder') options.folder_path = folder.value
  submitting.value = true; error.value = ''
  try {
    const result = await exportProjectAssets(kb, options)
    if (token !== generation) return
    jobs.value.unshift(result.data); schedule(token)
  } catch (err) { if (token === generation) error.value = message(err) }
  finally { if (token === generation) submitting.value = false }
}
async function download(job: ExportJob) {
  if (downloading.value) return
  const token = generation; const kb = props.kbId
  downloading.value = job.id; error.value = ''
  try {
    const current = await getDraftExport(kb, job.id)
    if (token !== generation || current.data.status !== 'ready') return
    const blob = await downloadDraftExport(kb, job.id)
    if (token === generation) downloadBlob(blob, job.file_name || 'knowledge-package.zip')
  } catch (err) { if (token === generation) error.value = message(err) }
  finally { if (token === generation) downloading.value = '' }
}
onBeforeUnmount(() => { generation++; clearTimeout(timer) })
</script>

<template>
  <t-dialog :visible="visible" header="下载知识库资料" width="min(640px, calc(100vw - 32px))" top="24px" @close="emit('update:visible', false)">
    <div class="knowledge-download">
      <t-alert v-if="error" theme="error" :message="error" />
      <label class="download-field">下载范围
        <t-radio-group v-model="scope" :disabled="submitting">
          <t-radio-button value="selected" :disabled="!ids?.length">所选文件（{{ ids?.length || 0 }}）</t-radio-button>
          <t-radio-button value="folder">文件夹</t-radio-button>
          <t-radio-button value="all">整个知识库</t-radio-button>
        </t-radio-group>
      </label>
      <label v-if="scope === 'folder'" class="download-field">选择文件夹
        <t-select v-model="folder" :options="folders" :loading="loading" :disabled="submitting" placeholder="选择文件夹（包含所有子文件夹）" filterable aria-label="下载文件夹" />
      </label>
      <p class="download-hint">{{ scope === 'selected' ? '仅打包所选资料。' : scope === 'folder' ? '包含文件夹及所有子文件夹中的资料。' : '包含整个知识库，不受当前页、搜索和筛选条件影响。' }}</p>
      <fieldset class="download-package-field">
        <legend>资料包内容</legend>
        <t-radio-group v-model="mode" :disabled="submitting" class="download-package-options" aria-label="资料包内容">
          <t-radio value="agent" class="download-package-option" :class="{ 'is-selected': mode === 'agent' }">
            <span class="download-package-copy">
              <span class="download-package-title">Agent 离线资料包 <span class="download-package-recommended">推荐</span></span>
              <span class="download-package-scenario">适合交给自己的 Agent 检索、分析和写作。</span>
              <span class="download-hint">包含上传原件、整理后的 Markdown 正文、已归档图片、可用历史版本、来源清单和 Agent 阅读说明。解压后即可离线读取。</span>
            </span>
          </t-radio>
          <t-radio value="originals" class="download-package-option" :class="{ 'is-selected': mode === 'originals' }">
            <span class="download-package-copy">
              <span class="download-package-title">原始文件 ZIP</span>
              <span class="download-package-scenario">适合备份，或使用原软件打开、编辑文件。</span>
              <span class="download-hint">保留当前原件和文件夹结构，手动笔记保存为 Markdown。附基本文件清单，不额外打包解析后的正文、归档图片和历史版本。</span>
            </span>
          </t-radio>
        </t-radio-group>
      </fieldset>
      <p class="download-hint">网页等没有原件的资料会在清单中标明；Agent 包会提供可用的 Markdown 正文，尚未解析成功的正文会标明不可用。</p>
      <p class="download-hint">每包最多 1000 份资料、200 MiB（含历史版本及图片）。超过限制时请按文件夹或所选文件分批下载。</p>
      <section v-if="jobs.length" class="download-jobs" aria-label="资料包下载记录" aria-live="polite">
        <strong>下载记录</strong>
        <div v-for="job in jobs" :key="job.id" class="download-job">
          <div class="download-job-info">
            <div class="download-job-heading"><strong>{{ downloadRecord(job).type }}</strong><span class="download-job-status">{{ statusLabel(job.status) }}</span></div>
            <dl class="download-job-details">
              <dt>下载范围</dt><dd>{{ downloadRecord(job).scope }}</dd>
              <dt>文件数量</dt><dd>{{ downloadRecord(job).count }}</dd>
              <dt>{{ downloadRecord(job).timeLabel }}</dt><dd>{{ downloadRecord(job).time }}</dd>
            </dl>
            <p v-if="job.error" class="download-error">{{ job.error }}</p>
          </div>
          <t-button v-if="job.status === 'ready'" size="small" variant="outline" :loading="downloading === job.id" :disabled="!!downloading" :aria-label="`下载 ${downloadRecord(job).type}，${downloadRecord(job).scope}，${downloadRecord(job).count}，${downloadRecord(job).time}`" @click="download(job)">下载 ZIP</t-button>
        </div>
        <t-button size="small" variant="text" @click="refresh()">刷新记录</t-button>
      </section>
    </div>
    <template #footer>
      <div class="download-actions">
        <t-button class="download-generate" theme="primary" :loading="submitting" :disabled="!ready" @click="create">生成资料包</t-button>
      </div>
    </template>
  </t-dialog>
</template>

<style scoped>
.knowledge-download { display: flex; flex-direction: column; align-items: stretch; gap: 16px; max-height: calc(100vh - 260px); max-height: calc(100dvh - 260px); overflow-y: auto; }
.knowledge-download > * { flex-shrink: 0; }
.download-actions { border-top: 1px solid var(--td-component-stroke); padding-top: 16px; }
.download-generate { width: 100%; }
.download-field { display: flex; flex-direction: column; gap: 10px; font-weight: 500; }
.download-package-field { margin: 0; padding: 0; border: 0; min-width: 0; }
.download-package-field legend { padding: 0; margin-bottom: 10px; font-weight: 500; }
.download-package-options { display: flex; flex-direction: column; gap: 12px; width: 100%; }
.download-package-option { box-sizing: border-box; align-items: flex-start; width: 100%; height: auto; margin: 0; padding: 12px; border: 1px solid var(--td-component-stroke); border-radius: 8px; white-space: normal; }
.download-package-option.is-selected { border-color: var(--td-brand-color); background: var(--td-brand-color-light); }
.download-package-option :deep(.t-radio__label) { flex: 1; min-width: 0; white-space: normal; }
.download-package-copy { display: flex; flex-direction: column; gap: 6px; }
.download-package-title { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; font-weight: 500; }
.download-package-recommended { font-size: 12px; color: var(--td-brand-color); }
.download-package-scenario { font-size: 13px; line-height: 1.6; }
.download-hint { color: var(--td-text-color-secondary); font-size: 13px; margin: 0; line-height: 1.6; }
.download-jobs { border-top: 1px solid var(--td-component-stroke); padding-top: 16px; }
.download-job { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 16px 0; }
.download-job + .download-job { border-top: 1px solid var(--td-component-stroke); }
.download-job-info { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.download-job-heading { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.download-job-status { color: var(--td-text-color-secondary); font-size: 12px; }
.download-job-details { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 4px 12px; margin: 8px 0 0; font-size: 13px; line-height: 1.6; }
.download-job-details dt { color: var(--td-text-color-secondary); }
.download-job-details dd { margin: 0; }
.download-job > .t-button { flex-shrink: 0; }
.download-error { color: var(--td-error-color); margin: 6px 0 0; }
</style>
