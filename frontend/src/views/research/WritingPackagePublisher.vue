<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { MessagePlugin } from 'tdesign-vue-next'
import * as api from '@/api/research'
import { listMyOrganizations, type Organization } from '@/api/organization'
import ShareToSpaceOrgSelect from '@/components/ShareToSpaceOrgSelect.vue'
import { errorMessage } from './workspaceState'
import { packageEntryValid, packagePublishEntries, packageRecipientPreview, packageReviewEntry, packageReviewWarnings, type PackageReviewEntry } from './writingPackages'

const props = defineProps<{ rules: api.WritingRule[]; templates: api.ResearchTemplate[] }>()
const emit = defineEmits<{ close: []; published: []; busy: [value: boolean] }>()
const step = ref(1), busy = ref(false), loading = ref(false), error = ref('')
const name = ref(''), description = ref(''), organizationId = ref(''), query = ref(''), confirmed = ref(false)
const entries = ref<PackageReviewEntry[]>([]), organizations = ref<Organization[]>([])
let requestKey = '', requestBody = '', disposed = false
const eligible = computed(() => props.rules.filter(rule => rule.status === 'active' && !rule.package_id))
const shown = computed(() => eligible.value.filter(rule => `${rule.name} ${rule.instruction} ${rule.library_name}`.includes(query.value.trim())))
const selectedOrg = computed(() => organizations.value.find(org => org.id === organizationId.value))
const validMetadata = computed(() => !!name.value.trim() && [...name.value.trim()].length <= 80 && [...description.value].length <= 400 && !!selectedOrg.value)
const reviewed = computed(() => entries.value.length > 0 && entries.value.every(entry => entry.reviewed && packageEntryValid(entry)))
const preview = computed(() => packageRecipientPreview(entries.value))
function templateName(id: string) { return props.templates.find(template => template.id === id)?.name || id || '通用写作' }
function toggle(rule: api.WritingRule, checked: boolean) {
  if (checked && entries.value.length < 20) entries.value.push(packageReviewEntry(rule))
  else if (!checked) entries.value = entries.value.filter(entry => entry.source_rule_id !== rule.id)
  confirmed.value = false
}
function advance() { step.value++; confirmed.value = false }
function close() {
  if (busy.value) return
  if ((entries.value.length || name.value || description.value) && !window.confirm('关闭后将放弃尚未发布的分享包，是否关闭？')) return
  emit('close')
}
async function publish() {
  if (busy.value || !reviewed.value || !validMetadata.value || !confirmed.value) return
  const payload = { name: name.value.trim(), description: description.value.trim(), organization_id: organizationId.value, entries: packagePublishEntries(entries.value), confirm_no_source: true }
  const encoded = JSON.stringify(payload)
  if (encoded !== requestBody) { requestBody = encoded; requestKey = crypto.randomUUID() }
  busy.value = true; error.value = ''
  try {
    const response = await api.publishWritingPackage({ ...payload, idempotency_key: requestKey })
    MessagePlugin.success(response.data.status === 'revoked' ? '这份分享包已被撤回，未重新发布' : '经验分享包已发布，团队成员可在自己的对话和写作任务中选用')
    emit('published')
  } catch (err) { error.value = errorMessage(err) }
  finally { busy.value = false }
}
watch(busy, value => emit('busy', value))
async function loadOrganizations() {
  loading.value = true; error.value = ''
  try {
    const response = await listMyOrganizations()
    if (!response.success) throw new Error(response.message || '团队列表加载失败')
    if (!disposed) organizations.value = (response.data?.organizations || []).filter(org => org.is_owner || org.my_role === 'admin' || org.my_role === 'editor')
  } catch (err) { if (!disposed) error.value = errorMessage(err) }
  finally { if (!disposed) loading.value = false }
}
void loadOrganizations()
onBeforeUnmount(() => { disposed = true })
defineExpose({ close })
</script>

<template>
  <section class="package-publisher" aria-label="独立经验分享">
    <nav class="package-steps" aria-label="分享步骤"><span :class="{ current: step === 1 }">1 挑选经验</span><span :class="{ current: step === 2 }">2 脱敏审阅</span><span :class="{ current: step === 3 }">3 预览并发布</span></nav>
    <p v-if="error" role="alert" class="package-error">{{ error }}</p>
    <template v-if="step === 1">
      <label>分享包名称<t-input v-model="name" aria-label="分享包名称" :maxlength="80" placeholder="例如：团队研究简报写作方法" /></label>
      <label>分享给团队<ShareToSpaceOrgSelect v-model="organizationId" :organizations="organizations" :loading="loading" placeholder="选择接收团队" /></label>
      <p v-if="!loading && !organizations.length" class="package-note">暂无可发布的团队。需要在团队中具有编辑或管理权限。<t-button variant="text" @click="loadOrganizations">重新加载</t-button></p>
      <label>用途说明（可选）<t-textarea v-model="description" aria-label="分享包用途说明" :maxlength="400" :autosize="{ minRows: 2, maxRows: 4 }" placeholder="说明适合什么写作场景，不填写原项目或人员信息" /></label>
      <t-input v-model="query" aria-label="搜索可分享经验" placeholder="搜索本人资料集中的已确认经验" clearable />
      <p class="package-note">已选 {{ entries.length }}/20 条。收到的分享包和他人共享资料集中的经验不能直接转发。</p>
      <div class="package-list"><label v-for="rule in shown" :key="rule.id" class="package-card package-pick"><input type="checkbox" :checked="entries.some(entry => entry.source_rule_id === rule.id)" :disabled="entries.length >= 20 && !entries.some(entry => entry.source_rule_id === rule.id)" @change="toggle(rule, ($event.target as HTMLInputElement).checked)" /><span><strong>{{ rule.name }}</strong><p>{{ rule.instruction }}</p><small>{{ rule.library_name }} · {{ templateName(rule.template_id) }} · v{{ rule.version }}（来源仅你可见）</small></span></label><p v-if="!shown.length" class="package-note">没有可分享的已确认经验，请先审阅候选经验。</p></div>
    </template>
    <template v-else-if="step === 2">
      <p>逐条编辑将对外发布的名称和表达要求，去掉人物、公司、具体数值、项目代号及保密信息。此处修改不改变原经验。</p>
      <p class="package-note">提示只检查常见邮箱、链接和数字，不能保证识别所有敏感内容；请人工审阅每一条，以及分享包名称和用途说明。</p>
      <article v-for="(entry, index) in entries" :key="entry.source_rule_id" class="package-card">
        <strong>{{ index + 1 }} · {{ templateName(entry.template_id) }}</strong>
        <label>对外经验名称<t-input v-model="entry.name" :aria-label="`第 ${index + 1} 条经验名称`" :maxlength="80" @update:model-value="entry.reviewed = false" /></label>
        <label>对外表达要求<t-textarea v-model="entry.instruction" :aria-label="`第 ${index + 1} 条表达要求`" :autosize="{ minRows: 3, maxRows: 8 }" @update:model-value="entry.reviewed = false" /></label>
        <p v-if="packageReviewWarnings(`${entry.name} ${entry.instruction}`).length" class="package-warning">请核对：{{ packageReviewWarnings(`${entry.name} ${entry.instruction}`).join('、') }}。</p>
        <p v-if="!packageEntryValid(entry)" class="package-error">请填写名称与表达要求，表达要求最多 1,200 字节。</p>
        <label class="package-check"><input v-model="entry.reviewed" type="checkbox" :disabled="!packageEntryValid(entry)" />我已审阅此条名称和正文，确认只保留可以分享的通用写作方法</label>
      </article>
    </template>
    <template v-else>
      <div class="package-preview" aria-label="接收者可见的分享包预览"><span class="package-note">接收者视角 · {{ selectedOrg?.name }}</span><h3>{{ name.trim() }}</h3><p v-if="description.trim()">{{ description.trim() }}</p><article v-for="(entry, index) in preview" :key="index" class="package-card"><strong>{{ entry.name }}</strong><small>{{ templateName(entry.template_id) }} · 发布版本 v1</small><p>{{ entry.instruction }}</p></article></div>
      <p v-if="packageReviewWarnings(`${name} ${description}`).length" class="package-warning">分享包名称或说明中包含{{ packageReviewWarnings(`${name} ${description}`).join('、') }}，请确认可以对外分享。</p>
      <p class="package-note">团队成员可按需选用这 {{ entries.length }} 条经验。发布内容固定；原经验后续修改不会自动同步。撤回会停止后续加载，已有回答与文稿不会删除。</p>
      <label class="package-check"><input v-model="confirmed" type="checkbox" :disabled="busy" />我已核对接收团队、包名、说明和全部经验，确认完成脱敏并仅发布以上内容</label>
    </template>
    <p class="app-page-note">仅分享已审阅的经验副本，不含原稿、修改记录、提示词及来源，也不授予原稿权限。</p>
    <footer class="package-footer"><t-button variant="text" :disabled="busy" @click="close">取消</t-button><t-button v-if="step > 1" variant="outline" :disabled="busy" @click="step--; confirmed = false">上一步</t-button><t-button v-if="step === 1" :disabled="!validMetadata || !entries.length || loading" @click="advance">开始脱敏审阅</t-button><t-button v-else-if="step === 2" :disabled="!reviewed" @click="advance">查看接收者预览</t-button><t-button v-else :disabled="!confirmed || !reviewed || !validMetadata" :loading="busy" @click="publish">发布给 {{ selectedOrg?.name }}</t-button></footer>
  </section>
</template>

<style scoped lang="less">
.package-publisher { display: grid; gap: 16px; line-height: 1.7; color: var(--td-text-color-primary); label { display: grid; gap: 8px; } p { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; } }
.package-steps { display: flex; gap: 20px; color: var(--td-text-color-secondary); .current { color: var(--td-brand-color); font-weight: 600; } }
.package-preview { background: var(--app-surface-muted); border-radius: var(--app-radius-md); padding: 16px; }
.package-list { max-height: 35dvh; overflow-y: auto; display: grid; gap: 10px; }
.package-card { display: grid; gap: 12px; border: 1px solid var(--app-border-subtle); border-radius: var(--app-radius-md); padding: 16px; background: var(--td-bg-color-container); }
.package-publisher .package-pick { display: flex; gap: 12px; align-items: flex-start; input { margin-top: 7px; } }
.package-publisher .package-check { display: flex; align-items: flex-start; gap: 10px; input { margin-top: 6px; flex-shrink: 0; } }
.package-preview { display: grid; gap: 12px; h3 { margin: 0; } }
.package-note, small { color: var(--td-text-color-secondary); font-size: var(--app-text-sm); }
.package-error { color: var(--td-error-color); }.package-warning { color: var(--td-warning-color); font-size: var(--app-text-md); }
.package-footer { position: sticky; bottom: -20px; display: flex; justify-content: flex-end; gap: 10px; flex-wrap: wrap; padding: 12px 0; background: var(--td-bg-color-container); border-top: 1px solid var(--app-border-subtle); }
@media (max-width: 640px) { .package-steps { gap: 8px; font-size: var(--app-text-sm); } }
</style>
