<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useAuthStore } from '@/stores/auth'
import { MessagePlugin } from 'tdesign-vue-next'
import * as api from '@/api/research'
import { applicableWritingRules, writingRuleSelection } from './writingExperience'
import { diffWikiLines } from '@/utils/wikiLineDiff'
import { errorMessage } from './workspaceState'
import WritingPackagePublisher from './WritingPackagePublisher.vue'

const props = withDefaults(defineProps<{ modelValue?: string[]; templateId?: string; selectable?: boolean; disabled?: boolean; initialView?: 'active' | 'candidate' | 'share' }>(), { modelValue: () => [], templateId: '', selectable: false, disabled: false, initialView: 'active' })
const emit = defineEmits<{ 'update:modelValue': [value: string[]] }>()
const auth = useAuthStore()
const libraries = ref<api.WritingLibrary[]>([])
const loading = ref(false); const busy = ref(false); const error = ref('')
const search = ref(''); const libraryId = ref(''); const status = ref<api.WritingRule['status']>(props.initialView === 'candidate' ? 'candidate' : 'active')
const reviewing = ref<api.WritingRule | null>(null); const reviewName = ref(''); const reviewInstruction = ref('')
const sourceDetails = ref<Record<string, { loading?: boolean; error?: string; instruction?: string; diff?: string }>>({})
const publishing = ref(false)
const publishingBusy = ref(false)
const publisher = ref<InstanceType<typeof WritingPackagePublisher> | null>(null)
const templates = ref<api.ResearchTemplate[]>([])
let request = 0; let initialActionApplied = false
const entryNotice = ref('')
const rules = computed(() => api.libraryWritingRules(libraries.value))
const selectableRules = computed(() => applicableWritingRules(rules.value, props.templateId))
const selected = computed(() => writingRuleSelection(props.modelValue, rules.value, props.templateId))
const counts = computed(() => ({ active: rules.value.filter(rule => rule.status === 'active').length, candidate: rules.value.filter(rule => rule.status === 'candidate').length }))
const shown = computed(() => (props.selectable ? selectableRules.value : rules.value.filter(rule => rule.status === status.value)).filter(rule => (!libraryId.value || rule.library_id === libraryId.value) && (!search.value.trim() || `${rule.name} ${rule.instruction} ${rule.library_name}`.toLowerCase().includes(search.value.trim().toLowerCase()))))
const shareableRules = computed(() => api.libraryWritingRules(libraries.value.filter(library => !library.package_id && !library.shared && library.can_edit)).filter(rule => rule.status === 'active'))
const currentLibrary = computed(() => libraries.value.find(library => api.writingLibraryKey(library) === libraryId.value))
const managedPackages = computed(() => libraries.value.filter(library => library.package_id && library.can_manage))
const locked = computed(() => loading.value || busy.value || props.disabled)
function templateName(id: string) { return templates.value.find(item => item.id === id)?.name || id || '通用写作' }
function canEdit(rule: api.WritingRule) { if (rule.package_id) return false; return libraries.value.some(item => item.knowledge_base_id === rule.knowledge_base_id && item.can_edit) }
async function refresh() {
  const token = ++request; loading.value = true; error.value = ''
  try {
    const response = await api.listWritingLibraries()
    if (token !== request) return
    libraries.value = response.data || []
    if (props.selectable) emit('update:modelValue', writingRuleSelection(props.modelValue, rules.value, props.templateId))
    const result = await api.listWritingTemplates(); if (token === request) templates.value = result.data || []
    if (token === request && !initialActionApplied) {
      initialActionApplied = true
      if (props.initialView === 'share') {
        if (!auth.hasRole('admin')) entryNotice.value = '发布经验包需要工作空间管理员或所有者权限。'
        else if (!shareableRules.value.length) { status.value = 'candidate'; entryNotice.value = '请先确认本人资料集中的候选经验，再分享。' }
        else publishing.value = true
      }
    }
  } catch (err) { if (token === request) { libraries.value = []; error.value = errorMessage(err) } }
  finally { if (token === request) loading.value = false }
}
function toggle(id: string, checked: boolean) {
  emit('update:modelValue', writingRuleSelection(checked ? [...selected.value, id] : selected.value.filter(item => item !== id), rules.value, props.templateId))
}
async function viewSource(rule: api.WritingRule, event: Event) {
  if (!(event.target as HTMLDetailsElement).open || sourceDetails.value[rule.id]?.loading || sourceDetails.value[rule.id]?.diff !== undefined) return
  sourceDetails.value[rule.id] = { loading: true }
  try {
    let before = '', after = '', instruction = ''
    if (rule.source_event_id && rule.source_page_id) {
      const response = await api.getWritingEvent(rule.knowledge_base_id, rule.source_page_id, rule.source_event_id)
      before = response.data.base_content || ''; after = response.data.content || ''; instruction = response.data.instruction || ''
    } else if (rule.source_proposal_id && rule.source_page_id) {
      const response = await api.listProposals(rule.knowledge_base_id, rule.source_page_id)
      const source = response.data.find(item => item.id === rule.source_proposal_id)
      if (!source) throw new Error('来源提案不在当前可读取范围内，请到原研究稿查看')
      before = source.base_content; after = source.content; instruction = source.instruction || ''
    }
    sourceDetails.value[rule.id] = { instruction, diff: diffWikiLines(before, after).map(line => `${line.type === 'add' ? '+' : line.type === 'del' ? '−' : ' '} ${line.text}`).join('\n') }
  } catch (err) { sourceDetails.value[rule.id] = { error: errorMessage(err) } }
}
function review(rule: api.WritingRule) { reviewing.value = rule; reviewName.value = rule.name; reviewInstruction.value = rule.instruction }
function closeReview(event?: Event) {
  event?.preventDefault(); event?.stopImmediatePropagation()
  if (busy.value) return
  if (reviewing.value && (reviewName.value !== reviewing.value.name || reviewInstruction.value !== reviewing.value.instruction) && !window.confirm('经验内容尚未确认，关闭后将放弃修改。是否关闭？')) return
  reviewing.value = null
}
async function approve() {
  const rule = reviewing.value
  if (!rule || locked.value || !reviewName.value.trim() || !reviewInstruction.value.trim()) return
  busy.value = true; error.value = ''
  try {
    await api.decideWritingRule(rule.knowledge_base_id, rule.id, { base_version: rule.version, status: 'active', name: reviewName.value.trim(), instruction: reviewInstruction.value.trim() })
    reviewing.value = null; status.value = 'active'; await refresh(); MessagePlugin.success('经验已确认')
  } catch (err) { error.value = errorMessage(err) }
  finally { busy.value = false }
}
async function revoke(rule: api.WritingRule) {
  if (locked.value) return
  busy.value = true
  try { await api.decideWritingRule(rule.knowledge_base_id, rule.id, { base_version: rule.version, status: 'revoked' }); await refresh() }
  catch (err) { error.value = errorMessage(err) }
  finally { busy.value = false }
}
async function withdrawPackage(library: api.WritingLibrary) {
  if (locked.value || !library.package_id || !library.package_version) return
  busy.value = true; error.value = ''
  try { await api.revokeWritingPackage(library.package_id, library.package_version); await refresh(); MessagePlugin.success('分享包已撤回，后续请求不再加载') }
  catch (err) { error.value = errorMessage(err) }
  finally { busy.value = false }
}
function published() { publishing.value = false; publishingBusy.value = false; void refresh() }
const closeLocked = computed(() => busy.value || !!reviewing.value || publishing.value)
defineExpose({ closeLocked })
function closePublishing(event?: Event) { event?.preventDefault(); event?.stopImmediatePropagation(); if (!publishingBusy.value) publisher.value?.close() }
watch(() => [auth.currentUserId, auth.currentTenantId], () => {
  request++; libraries.value = []; sourceDetails.value = {}; reviewing.value = null; publishing.value = false; publishingBusy.value = false
  emit('update:modelValue', []); void refresh()
})
watch(() => props.templateId, () => { if (!loading.value) emit('update:modelValue', selected.value) })
void refresh()
onBeforeUnmount(() => { request++ })
</script>

<template>
  <section class="writing-library-browser" aria-label="写作经验库">
    <div class="library-counts" aria-label="经验统计"><span>{{ counts.active }} 条已确认</span><span>{{ counts.candidate }} 条待审阅</span><span>{{ libraries.length }} 个经验来源</span></div>
    <div class="library-toolbar"><t-input v-model="search" placeholder="搜索经验名称、要求或经验库" aria-label="搜索写作经验" clearable /><t-select v-model="libraryId" aria-label="筛选经验库"><t-option value="" label="全部可访问经验库" /><t-option v-for="library in libraries" :key="api.writingLibraryKey(library)" :value="api.writingLibraryKey(library)" :label="`${library.name}${library.package_id ? ` · ${library.organization_name || '团队'} · 独立分享包` : library.shared ? ' · 共享资料集' : ''}`" /></t-select><t-button variant="text" :disabled="locked" @click="refresh">刷新</t-button></div>
    <div v-if="!selectable" class="library-toolbar"><div class="library-tabs" role="group" aria-label="经验状态"><button v-for="item in (['active', 'candidate', 'revoked'] as const)" :key="item" type="button" :aria-pressed="status === item" :class="{ active: status === item }" @click="status = item">{{ { active: '已确认', candidate: '待审阅', revoked: '已撤销' }[item] }}</button></div><t-button v-if="auth.hasRole('admin')" variant="outline" :disabled="locked || !shareableRules.length" @click="publishing = true">挑选经验并分享</t-button></div>
    <p v-if="currentLibrary?.package_id" class="library-note">分享团队：{{ currentLibrary.organization_name || '已不可用' }}。{{ currentLibrary.description || '已审阅的独立经验版本，不包含原稿和修改记录。' }}</p>
    <p v-if="error" class="library-error" role="alert">{{ error }}</p>
    <p v-if="loading" role="status">正在加载写作经验…</p>
    <p v-else-if="!shown.length" class="library-empty">{{ search || libraryId ? '没有匹配的经验，请调整筛选。' : selectable ? '当前文种暂无已确认经验，可以直接开始写作。' : '暂无经验。在研究稿的「写作记录与学习」中提炼后，可在此审阅。' }}</p>
    <div v-else class="library-rules"><article v-for="rule in shown" :key="rule.id" class="library-rule" :class="{ selected: selected.includes(rule.id) }"><div class="library-rule-title"><label><input v-if="selectable" type="checkbox" :checked="selected.includes(rule.id)" :disabled="locked || (!selected.includes(rule.id) && selected.length >= 5)" @change="toggle(rule.id, ($event.target as HTMLInputElement).checked)" /><strong>{{ rule.name }}</strong></label><span>v{{ rule.version }}</span></div><p>{{ rule.instruction }}</p><div class="library-rule-meta"><span>{{ rule.library_name }} · {{ templateName(rule.template_id) }}</span><span>{{ rule.package_id ? '已审阅的独立分享版本' : rule.source_event_id || rule.source_proposal_id ? '来自真实改稿' : '人工整理' }}</span></div><details v-if="!selectable && (rule.source_event_id || rule.source_proposal_id)" class="library-source" @toggle="viewSource(rule, $event)"><summary>查看来源修改</summary><p v-if="sourceDetails[rule.id]?.loading" role="status">正在读取来源…</p><p v-else-if="sourceDetails[rule.id]?.error" role="alert" class="library-error">{{ sourceDetails[rule.id]?.error }}</p><template v-else-if="sourceDetails[rule.id]"><p>本轮要求：{{ sourceDetails[rule.id]?.instruction || '手工修改，未提交提示词' }}</p><pre>{{ sourceDetails[rule.id]?.diff || '无正文差异' }}</pre></template></details><div v-if="!selectable && canEdit(rule) && rule.status !== 'revoked'" class="library-actions"><t-button v-if="rule.status === 'candidate'" size="small" :disabled="locked" @click="review(rule)">审阅并确认</t-button><t-popconfirm content="撤销后停止后续使用，已有记录仍保留。" @confirm="revoke(rule)"><t-button size="small" variant="text" :disabled="locked">{{ rule.status === 'candidate' ? '放弃候选' : '撤销经验' }}</t-button></t-popconfirm></div></article></div>
    <p v-if="selectable" class="library-selection" aria-live="polite">已选 {{ selected.length }}/5 条 <t-button size="small" variant="text" :disabled="locked || !selected.length" @click="emit('update:modelValue', [])">清空选择</t-button></p>
    <section v-if="!selectable && managedPackages.length" class="library-packages" aria-label="我发布的经验分享包"><strong>我发布的分享包</strong><article v-for="library in managedPackages" :key="library.package_id" class="library-package"><div><strong>{{ library.name }}</strong><p>{{ library.organization_name || '团队已不可用' }} · {{ library.rules.length }} 条 · {{ library.package_status === 'revoked' ? '已撤回' : library.available ? '已发布' : '当前不可用' }}</p><p v-if="library.description">{{ library.description }}</p></div><t-popconfirm v-if="library.package_status === 'published'" content="撤回后团队不能继续加载本包经验，已有回答和文稿仍保留。" @confirm="withdrawPackage(library)"><t-button size="small" variant="text" :disabled="locked">撤回分享</t-button></t-popconfirm></article></section>
    <footer class="app-page-note">
      <p v-if="entryNotice" role="status">{{ entryNotice }}</p>
      <p v-if="selectable">{{ templateName(templateId) }} · 最多 5 条；经验仅约束表达，事实以资料为准。</p>
      <p v-else>分享包仅含已审阅经验，不含原稿及修改记录，也不授予原稿权限；撤回或退出团队后停止新请求使用，已有内容保留。</p>
    </footer>
    <t-dialog :visible="!!reviewing" header="审阅写作经验" :close-on-overlay-click="false" :close-on-esc-keydown="!busy" :confirm-btn="{ content: '确认启用', loading: busy, disabled: !reviewName.trim() || !reviewInstruction.trim() }" @close="closeReview($event.e)" @confirm="approve"><template #closeBtn><t-button variant="text" shape="square" aria-label="关闭经验审阅" :disabled="busy" @click="closeReview()"><t-icon name="close" /></t-button></template><div class="library-review"><label>经验名称<t-input v-model="reviewName" :maxlength="80" :disabled="busy" /></label><label>表达要求<t-textarea v-model="reviewInstruction" :disabled="busy" :autosize="{ minRows: 5, maxRows: 12 }" /></label><p v-if="error" role="alert" class="library-error">{{ error }}</p><p class="app-page-note">仅保留写作方法，删除具体人物、公司、数字和事实结论。</p></div></t-dialog>
    <t-dialog :visible="publishing" header="独立分享写作经验" width="min(880px, 94vw)" :footer="false" :close-on-overlay-click="false" :close-on-esc-keydown="!publishingBusy" @close="closePublishing($event.e)"><template #closeBtn><t-button variant="text" shape="square" aria-label="关闭独立经验分享" :disabled="publishingBusy" @click="closePublishing()"><t-icon name="close" /></t-button></template><WritingPackagePublisher v-if="publishing" ref="publisher" :rules="shareableRules" :templates="templates" @close="publishing = false" @busy="publishingBusy = $event" @published="published" /></t-dialog>
  </section>
</template>

<style scoped lang="less">
.writing-library-browser { display: grid; gap: 16px; color: var(--td-text-color-primary); }
.library-counts, .library-rule-meta, .library-actions, .library-rule-title { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
.library-counts, .library-note, .library-rule-meta { font-size: var(--app-text-sm); color: var(--td-text-color-secondary); line-height: 1.7; }
.library-toolbar { display: flex; gap: 12px; align-items: center; .t-input__wrap, .t-select__wrap { flex: 1; min-width: 0; } }
.library-tabs { display: flex; gap: 8px; flex: 1; button { background: none; color: var(--td-text-color-secondary); border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-md); padding: 8px 12px; cursor: pointer; } button.active { color: var(--td-text-color-primary); background: var(--app-surface-muted); } }
.library-rules { display: grid; gap: 12px; max-height: 44dvh; overflow-y: auto; }
.library-rule { border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-lg); padding: 16px; display: grid; gap: 10px; p { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.8; margin: 0; } &.selected { border-color: var(--td-brand-color); } }
.library-rule-title { justify-content: space-between; label { display: flex; gap: 10px; align-items: center; } span { color: var(--td-text-color-secondary); font-size: var(--app-text-sm); } }
.library-empty { padding: 24px; text-align: center; line-height: 1.9; color: var(--td-text-color-secondary); }
.library-review { display: grid; gap: 16px; label { display: grid; gap: 8px; } }
.library-source { summary { cursor: pointer; color: var(--td-text-color-secondary); } pre { max-height: 220px; overflow: auto; white-space: pre-wrap; background: var(--app-surface-muted); padding: 12px; } }
.library-packages { display: grid; gap: 10px; border-top: 1px solid var(--app-border-subtle); padding-top: 16px; }
.library-package { display: flex; justify-content: space-between; align-items: center; gap: 16px; border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-md); padding: 12px; p { margin: 4px 0 0; font-size: var(--app-text-sm); color: var(--td-text-color-secondary); } }
.library-error { color: var(--td-error-color); } .library-selection { margin: 0; }
@media (max-width: 640px) { .library-toolbar { flex-wrap: wrap; .t-input__wrap, .t-select__wrap { flex-basis: 100%; } } }
</style>
