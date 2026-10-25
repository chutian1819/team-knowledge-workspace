<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useSettingsStore } from '@/stores/settings'
import * as api from '@/api/research'
import WritingLibraryBrowser from '@/views/research/WritingLibraryBrowser.vue'
import { errorMessage } from '@/views/research/workspaceState'
const props = defineProps<{ disabled?: boolean }>()
const settings = useSettingsStore()
const route = useRoute(); const router = useRouter()
const visible = ref(false); const templates = ref<api.ResearchTemplate[]>([]); const error = ref('')
let generation = 0
watch(visible, async value => {
  const current = ++generation
  if (!value) return
  error.value = ''
  try {
    const response = await api.listWritingTemplates(); if (current === generation) templates.value = response.data || []
  } catch (err) { if (current === generation) error.value = errorMessage(err) }
})
watch(() => [route.path, route.query.writing, props.disabled] as const, async ([path, intent, disabled]) => {
  if (path !== '/platform/creatChat' || intent !== 'choose' || disabled) return
  visible.value = true
  const query = { ...route.query }; delete query.writing
  await router.replace({ path, query })
}, { immediate: true })
function changeTemplate(value: string) { settings.writingTemplateId = value; settings.selectedWritingRuleIds = [] }
</script>
<template>
  <button type="button" class="writing-chat-trigger" :class="{ selected: settings.selectedWritingRuleIds.length }" :disabled="disabled" aria-haspopup="dialog" :aria-expanded="visible" @click="visible = true"><t-icon name="edit" /><span>写作经验<template v-if="settings.selectedWritingRuleIds.length"> · {{ settings.selectedWritingRuleIds.length }}</template></span></button>
  <t-dialog v-model:visible="visible" header="为这次对话选择写作经验" width="min(850px, 94vw)" :footer="false" :close-on-overlay-click="false">
    <template #closeBtn><t-button variant="text" shape="square" aria-label="关闭写作经验选择" @click="visible = false"><t-icon name="close" /></t-button></template>
    <div class="writing-chat-picker"><label>本次写作类型<t-select :value="settings.writingTemplateId" aria-label="对话写作文种" :disabled="props.disabled" @change="changeTemplate($event as string)"><t-option value="" label="通用写作" /><t-option v-for="template in templates" :key="template.id" :value="template.id" :label="template.name" /></t-select></label><p v-if="error" role="alert">{{ error }}</p><WritingLibraryBrowser v-if="visible" v-model="settings.selectedWritingRuleIds" :template-id="settings.writingTemplateId" selectable :disabled="disabled" /><p class="writing-chat-note">经验用于本对话后续消息，可随时清空；新对话默认不选用。</p><t-button block @click="visible = false">完成选择</t-button></div>
  </t-dialog>
</template>
<style scoped lang="less">
.writing-chat-trigger { display: inline-flex; gap: 5px; align-items: center; flex-shrink: 0; border: 1px solid transparent; border-radius: var(--app-radius-md); padding: 5px 8px; background: none; color: var(--td-text-color-secondary); font: inherit; font-size: var(--app-text-sm); cursor: pointer; &.selected { color: var(--td-brand-color); border-color: var(--app-border-subtle); } &:disabled { opacity: .5; cursor: default; } }
.writing-chat-picker { display: grid; gap: 16px; max-height: 75dvh; overflow-y: auto; label { display: grid; gap: 8px; } }
.writing-chat-note { font-size: var(--app-text-sm); line-height: 1.7; color: var(--td-text-color-secondary); }
</style>
